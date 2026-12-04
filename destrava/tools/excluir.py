"""
Agente de exclusão de eventos no Google Calendar.

Recebe o ID de um evento já identificado (pelo Supervisor ou pelo painel
manual), confere que ele existe e o exclui. Não interpreta linguagem natural
nem usa LLM. A confirmação do usuário acontece ANTES da chamada.

    excluir_evento_agenda(id_evento)  -> dict {sucesso, codigo, mensagem, ...}
    AgenteExcluir().executar_json({"id": ...}) -> JSON padrão dos agentes

Escopo OAuth: calendar (escrita).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from googleapiclient.errors import HttpError

from destrava.core import config
from destrava.core.google_client import (
    atualizar_evento,
    excluir_evento,
    get_service,
    obter_evento,
)
from destrava.core.models import ErroInfo, Etapa, Fluxo, RespostaAgente

__all__ = ["AgenteExcluir", "excluir_evento_agenda"]


def _valor_temporal_ical(valor: str, tzid: str | None = None) -> date | datetime:
    if len(valor) == 8 and "T" not in valor:
        return datetime.strptime(valor, "%Y%m%d").date()

    formato = "%Y%m%dT%H%M%SZ" if valor.endswith("Z") else "%Y%m%dT%H%M%S"
    momento = datetime.strptime(valor, formato)
    if valor.endswith("Z"):
        return momento.replace(tzinfo=timezone.utc)
    if tzid:
        try:
            return momento.replace(tzinfo=ZoneInfo(tzid))
        except ZoneInfoNotFoundError as erro:
            raise ValueError(f"Fuso horário inválido na recorrência: {tzid}.") from erro
    return momento.replace(tzinfo=config.FUSO)


def _valor_inicio_google(valor: str | dict) -> date | datetime:
    if isinstance(valor, dict):
        if isinstance(valor.get("dateTime"), str):
            valor = valor["dateTime"]
        elif isinstance(valor.get("date"), str):
            valor = valor["date"]
        else:
            raise ValueError("O horário original da ocorrência está inválido.")
    if not isinstance(valor, str):
        raise ValueError("O horário original da ocorrência está inválido.")
    try:
        if len(valor) == 10:
            return date.fromisoformat(valor)
        return datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError as erro:
        raise ValueError("O horário original da ocorrência está inválido.") from erro


def _como_utc(valor: datetime) -> datetime:
    if valor.tzinfo is None:
        return valor.replace(tzinfo=config.FUSO).astimezone(timezone.utc)
    return valor.astimezone(timezone.utc)


def _comparar_temporais(esquerda: date | datetime, direita: date | datetime) -> int:
    if isinstance(esquerda, datetime) != isinstance(direita, datetime):
        raise ValueError("A recorrência mistura datas e horários incompatíveis.")
    if isinstance(esquerda, datetime) and isinstance(direita, datetime):
        esquerda, direita = _como_utc(esquerda), _como_utc(direita)
    return (esquerda > direita) - (esquerda < direita)


def _ate_antes_da_ocorrencia(inicio_original: date | datetime) -> str:
    if isinstance(inicio_original, datetime):
        limite = _como_utc(inicio_original) - timedelta(seconds=1)
        return limite.strftime("%Y%m%dT%H%M%SZ")
    return (inicio_original - timedelta(days=1)).strftime("%Y%m%d")


def _truncar_recurrence(
    recorrencia: list[str],
    inicio_original: str | dict,
    inicio_serie: str | dict | None = None,
) -> list[str]:
    """Mantém apenas as ocorrências anteriores ao início original selecionado."""
    corte = _valor_inicio_google(inicio_original)
    inicio_serie_temporal = (
        _valor_inicio_google(inicio_serie) if inicio_serie is not None else None
    )
    resultado: list[str] = []

    for linha in recorrencia:
        propriedade, separador, valor = linha.partition(":")
        if not separador:
            raise ValueError("A recorrência contém uma linha inválida.")
        nome, *parametros = propriedade.split(";")
        nome = nome.upper()

        if nome == "RRULE":
            if (
                inicio_serie_temporal is not None
                and _comparar_temporais(corte, inicio_serie_temporal) <= 0
            ):
                continue
            partes = valor.split(";")
            regra: list[str] = []
            ate_existente: str | None = None
            for parte in partes:
                chave, igual, conteudo = parte.partition("=")
                if not igual:
                    raise ValueError("A recorrência contém uma regra RRULE inválida.")
                if chave.upper() == "COUNT":
                    raise ValueError(
                        "A série usa COUNT; não é seguro truncá-la sem recalcular suas ocorrências."
                    )
                if chave.upper() == "UNTIL":
                    ate_existente = conteudo
                    continue
                regra.append(parte)

            if not any(parte.upper().startswith("FREQ=") for parte in regra):
                raise ValueError("A recorrência contém uma regra RRULE sem frequência.")

            ate_novo = _ate_antes_da_ocorrencia(corte)
            if ate_existente:
                valor_antigo = _valor_temporal_ical(ate_existente)
                valor_novo = _valor_temporal_ical(ate_novo)
                if _comparar_temporais(valor_antigo, valor_novo) <= 0:
                    ate_novo = ate_existente
            regra.append(f"UNTIL={ate_novo}")
            resultado.append(f"{propriedade.split(';', 1)[0]}:{';'.join(regra)}")
        elif nome == "RDATE":
            parametros_dict = {
                chave.upper(): conteudo
                for parametro in parametros
                for chave, separador_param, conteudo in [parametro.partition("=")]
                if separador_param
            }
            tzid = parametros_dict.get("TZID")
            valores_anteriores = []
            for item in valor.split(","):
                inicio_item = item.split("/", 1)[0]
                temporal = _valor_temporal_ical(inicio_item, tzid)
                if _comparar_temporais(temporal, corte) < 0:
                    valores_anteriores.append(item)
            if valores_anteriores:
                resultado.append(f"{propriedade}:{','.join(valores_anteriores)}")
        else:
            resultado.append(linha)

    return resultado


def excluir_evento_agenda(
    id_evento: str,
    *,
    id_calendario: str = "primary",
    servico=None,
    escopo: str = "ocorrencia",
    inicio_original: str | dict | None = None,
) -> dict[str, Any]:
    """Confere a existência e exclui o evento indicado por ID.

    Retorno estruturado: o chamador inspeciona ``sucesso`` e ``codigo``
    (excluido, id_invalido, nao_encontrado, sem_permissao,
    erro_google_calendar, erro_inesperado) sem interpretar texto.
    """
    if not isinstance(id_evento, str) or not id_evento.strip():
        return {
            "sucesso": False,
            "codigo": "id_invalido",
            "mensagem": "O ID do evento deve ser uma string não vazia.",
        }
    id_evento = id_evento.strip()
    if escopo not in ("ocorrencia", "todas", "esta_e_seguintes"):
        return {
            "sucesso": False,
            "codigo": "escopo_invalido",
            "mensagem": "O escopo de exclusão informado é inválido.",
        }
    if escopo == "esta_e_seguintes" and not inicio_original:
        return {
            "sucesso": False,
            "codigo": "inicio_original_invalido",
            "mensagem": "O início original da ocorrência é necessário para truncar a série.",
        }

    try:
        servico = servico or get_service([config.ESCOPO_CALENDARIO])
        evento = obter_evento(servico, id_evento, id_calendario=id_calendario)

        if evento.get("status") == "cancelled":
            return {
                "sucesso": False,
                "codigo": "nao_encontrado",
                "id_evento": id_evento,
                "mensagem": "Este evento já está cancelado ou excluído.",
            }

        titulo = evento.get("summary") or "Evento sem título"
        if escopo == "esta_e_seguintes":
            recorrencia = evento.get("recurrence")
            inicio_serie = evento.get("start")
            if (
                not isinstance(recorrencia, list)
                or not recorrencia
                or not isinstance(inicio_serie, dict)
            ):
                return {
                    "sucesso": False,
                    "codigo": "recorrencia_invalida",
                    "id_evento": id_evento,
                    "mensagem": "A série não possui regra e início válidos para ser truncada.",
                }
            try:
                recorrencia_atualizada = _truncar_recurrence(
                    recorrencia, inicio_original, inicio_serie
                )
            except (TypeError, ValueError) as erro:
                return {
                    "sucesso": False,
                    "codigo": "recorrencia_nao_suportada",
                    "id_evento": id_evento,
                    "mensagem": f"Não foi possível truncar a recorrência com segurança: {erro}",
                }

            possui_ocorrencias = any(
                linha.startswith(("RRULE:", "RDATE", "RRULE;"))
                for linha in recorrencia_atualizada
            )
            if possui_ocorrencias:
                atualizar_evento(
                    servico,
                    id_evento,
                    {"recurrence": recorrencia_atualizada},
                    id_calendario=id_calendario,
                )
            else:
                excluir_evento(servico, id_evento, id_calendario=id_calendario)
        else:
            excluir_evento(servico, id_evento, id_calendario=id_calendario)
        return {
            "sucesso": True,
            "codigo": "excluido",
            "id_evento": id_evento,
            "titulo": titulo,
            "inicio": evento.get("start"),
            "escopo": escopo,
            "mensagem": f"O evento '{titulo}' foi excluído com sucesso.",
        }
    except HttpError as erro:
        status = getattr(erro.resp, "status", None)
        if status in (404, 410):
            codigo, mensagem = "nao_encontrado", "O evento não foi encontrado ou já foi excluído."
        elif status == 403:
            codigo, mensagem = "sem_permissao", "Não há permissão para consultar ou excluir este evento."
        else:
            codigo, mensagem = "erro_google_calendar", f"A API do Google Calendar retornou erro HTTP {status}."
        return {"sucesso": False, "codigo": codigo, "id_evento": id_evento, "mensagem": mensagem}
    except Exception as erro:
        return {
            "sucesso": False,
            "codigo": "erro_inesperado",
            "id_evento": id_evento,
            "mensagem": f"Não consegui excluir o evento: {erro}",
        }


class AgenteExcluir:
    """Agente responsável por excluir eventos no Google Calendar."""

    def __init__(self, servico=None):
        self._servico = servico

    def executar_json(self, entrada: dict) -> dict:
        """Recebe {"id": "..."} e devolve o JSON padrão dos agentes.

        Sucesso: acao "evento_excluido" e dados {"evento_id", "titulo"}.
        Erro: status "erro" e erro {tipo: codigo, mensagem}.
        """
        fluxo = Fluxo(
            inicio=Etapa(etapa="validacao"),
            meio=Etapa(etapa="google_calendar"),
            fim=Etapa(etapa="conferencia"),
        )
        id_evento = entrada.get("id") if isinstance(entrada, dict) else None
        escopo = entrada.get("escopo", "ocorrencia") if isinstance(entrada, dict) else "ocorrencia"
        inicio_original = (
            entrada.get("inicio_original") if isinstance(entrada, dict) else None
        )
        resultado = excluir_evento_agenda(
            id_evento,
            servico=self._servico,
            escopo=escopo,
            inicio_original=inicio_original,
        )

        if not resultado["sucesso"]:
            if resultado["codigo"] == "id_invalido":
                fluxo.inicio.status = "erro"
            else:
                fluxo.inicio.status = "ok"
                fluxo.meio.status = "erro"
            return RespostaAgente(
                status="erro",
                acao="evento_nao_excluido",
                fluxo=fluxo,
                erro=ErroInfo(tipo=resultado["codigo"], mensagem=resultado["mensagem"]),
            ).model_dump(mode="json")

        fluxo.inicio.status = fluxo.meio.status = fluxo.fim.status = "ok"
        fluxo.meio.detalhe = {"evento_id": resultado["id_evento"]}
        return RespostaAgente(
            status="sucesso",
            acao="evento_excluido",
            dados={
                "evento_id": resultado["id_evento"],
                "titulo": resultado["titulo"],
                "escopo": resultado["escopo"],
            },
            fluxo=fluxo,
        ).model_dump(mode="json")
