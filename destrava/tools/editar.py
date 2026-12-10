"""
Agente de edição de eventos no Google Calendar.

Segue a mesma lógica dos agentes de visualização e de criação: recebe um JSON
e devolve um JSON, sem usar LLM.

    executar_json(entrada) -> recebe {"id", "titulo"?, "inicio"?, "fim"?,
                              "descricao"?, "local"?}, confere o evento no
                              Google, altera só os campos enviados e devolve o
                              evento atualizado em JSON.

O evento a alterar é identificado pelo ID (o Supervisor ou o painel manual já
sabem qual é). Escopo OAuth: calendar (escrita).

Evento recorrente: o mesmo escopo da exclusão.
    "ocorrencia"        -> o ID é o da ocorrência; só ela muda.
    "todas"             -> o ID é o da série; título, descrição, local e
                           recorrência mudam na série, e um novo horário desloca
                           todas as ocorrências pelo mesmo tanto que a ocorrência
                           escolhida ("inicio_ocorrencia") foi deslocada.
    "esta_e_seguintes"  -> a série original termina antes da ocorrência
                           ("inicio_original") e uma nova série, com as
                           alterações, começa nela.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ValidationError, field_validator, model_validator

from destrava.core import config
from destrava.core.google_client import (
    atualizar_evento,
    excluir_evento,
    get_service,
    inserir_evento,
    obter_evento,
)
from destrava.core.models import (
    ErroInfo,
    Etapa,
    Fluxo,
    Periodo,
    RespostaAgente,
    validar_recurrence,
)


class PedidoEdicao(BaseModel):
    """Pedido de entrada do agente de edição: o ID e os campos que mudam.

    Campos ausentes (None) ficam como estão. Datas sem fuso valem no horário
    de config.FUSO. Início e fim, se enviados, vêm juntos e em ordem.
    """

    id: str
    titulo: str | None = None
    inicio: datetime | None = None
    fim: datetime | None = None
    descricao: str | None = None
    local: str | None = None
    recurrence: list[str] | None = None
    # Evento recorrente (ver o topo do módulo). Sem escopo: evento comum.
    escopo: Literal["ocorrencia", "todas", "esta_e_seguintes"] | None = None
    inicio_ocorrencia: datetime | None = None
    fim_ocorrencia: datetime | None = None
    inicio_original: str | None = None

    @field_validator("id", mode="before")
    @classmethod
    def _id_obrigatorio(cls, valor):
        if not isinstance(valor, str) or not valor.strip():
            raise ValueError("O ID do evento é obrigatório.")
        return valor.strip()

    @field_validator("titulo")
    @classmethod
    def _titulo_nao_vazio(cls, valor: str | None) -> str | None:
        if valor is not None and not valor.strip():
            raise ValueError("O título do evento não pode ficar vazio.")
        return valor.strip() if valor is not None else None

    @field_validator("recurrence")
    @classmethod
    def _recorrencia_valida(cls, valor: list[str] | None) -> list[str] | None:
        return validar_recurrence(valor)

    @field_validator("inicio", "fim", "inicio_ocorrencia", "fim_ocorrencia")
    @classmethod
    def _no_fuso_do_projeto(cls, valor: datetime | None) -> datetime | None:
        if valor is None:
            return None
        if valor.tzinfo is None:
            return valor.replace(tzinfo=config.FUSO)
        return valor.astimezone(config.FUSO)

    @model_validator(mode="after")
    def _horarios_coerentes(self):
        if (self.inicio is None) != (self.fim is None):
            raise ValueError("Envie início e fim juntos para mudar o horário.")
        if self.inicio is not None and self.fim is not None and self.inicio >= self.fim:
            raise ValueError("O início deve ser anterior ao fim.")
        if self.escopo == "ocorrencia" and self.recurrence is not None:
            raise ValueError(
                "A recorrência vale para a série: escolha todas as ocorrências "
                "ou esta e as seguintes para mudar a regra."
            )
        if self.escopo in ("todas", "esta_e_seguintes") and self.inicio is not None \
                and self.inicio_ocorrencia is None:
            raise ValueError("Informe o início da ocorrência para mudar o horário da série.")
        if self.escopo == "esta_e_seguintes" and not self.inicio_original:
            raise ValueError("Informe o início original da ocorrência.")
        return self


def _move_para_o_passado(pedido: PedidoEdicao, atual: dict[str, Any]) -> bool:
    """Novo início no passado. Manter o horário de um evento antigo continua valendo."""
    if pedido.inicio is None or pedido.inicio > datetime.now(config.FUSO):
        return False
    inicio = atual.get("start", {})
    bruto = inicio.get("dateTime") or inicio.get("date")
    if not bruto:
        return True
    antes = datetime.fromisoformat(bruto.replace("Z", "+00:00"))
    if antes.tzinfo is None:
        antes = antes.replace(tzinfo=config.FUSO)
    return antes != pedido.inicio


def montar_alteracoes(pedido: PedidoEdicao) -> dict[str, Any]:
    """Corpo do PATCH do Google com só os campos enviados."""
    alteracoes: dict[str, Any] = {}
    if pedido.titulo is not None:
        alteracoes["summary"] = pedido.titulo
    if pedido.descricao is not None:
        alteracoes["description"] = pedido.descricao
    if pedido.local is not None:
        alteracoes["location"] = pedido.local
    if pedido.recurrence is not None:
        alteracoes["recurrence"] = pedido.recurrence
    if pedido.inicio is not None and pedido.fim is not None:
        alteracoes["start"] = {"dateTime": pedido.inicio.isoformat(), "timeZone": str(config.FUSO)}
        alteracoes["end"] = {"dateTime": pedido.fim.isoformat(), "timeZone": str(config.FUSO)}
    return alteracoes


# Prefixo do título dos blocos criados a partir de um plano (encaixe_pomodoro.py).
PREFIXO_TAREFA = "[Destrava]"


def e_tarefa_do_plano(evento: dict[str, Any]) -> bool:
    """O evento do Google é uma etapa agendada pelo Destrava."""
    privado = evento.get("extendedProperties", {}).get("private", {})
    return (evento.get("summary") or "").startswith(PREFIXO_TAREFA) or bool(privado.get("meta"))


def tarefa_concluida(evento: dict[str, Any]) -> bool:
    return evento.get("extendedProperties", {}).get("private", {}).get("concluido") == "true"


def fracao_do_trabalho(evento: dict[str, Any]) -> float | None:
    """Quanto da etapa este evento representa (1.0 se a etapa não foi dividida).

    Cada parte guarda os story points da etapa inteira, então o tempo de uma parte
    só pode ser comparado com a fração do trabalho que ela cobre, lida da
    descrição escrita pelo encaixe (encaixe_pomodoro.py). None: o evento é uma
    parte, mas a descrição não diz o tamanho dela.
    """
    descricao = evento.get("description") or ""
    parte = re.search(r"Parte \d+/\d+: (\d+) minutos de trabalho nesta parte", descricao)
    if parte is None:
        return None if re.search(r"Parte \d+/\d+", evento.get("summary") or "") else 1.0
    total = re.search(r"Trabalho estimado: (\d+) minutos", descricao)
    if total is None or int(total.group(1)) <= 0 or int(parte.group(1)) <= 0:
        return None
    return int(parte.group(1)) / int(total.group(1))


def alteracao_de_conclusao(evento: dict[str, Any], tempo_gasto_minutos: int) -> dict[str, Any]:
    """Corpo do PATCH que marca a tarefa como feita, sem mexer em mais nada.

    A marca fica no próprio evento (propriedade privada do app). As outras
    propriedades privadas são reenviadas para não se perderem.
    """
    privado = evento.get("extendedProperties", {}).get("private", {})
    marcas = {"concluido": "true", "tempo_gasto_minutos": str(tempo_gasto_minutos)}
    return {"extendedProperties": {"private": {**privado, **marcas}}}


def evento_resumido(evento: dict[str, Any]) -> dict[str, Any]:
    """Converte o evento bruto do Google para o formato dos agentes."""
    inicio = evento.get("start", {})
    fim = evento.get("end", {})
    privado = evento.get("extendedProperties", {}).get("private", {})
    meta = privado.get("meta")
    resumo: dict[str, Any] = {
        "id": evento.get("id"),
        "titulo": evento.get("summary") or "(sem título)",
        "inicio": inicio.get("dateTime") or inicio.get("date"),
        "fim": fim.get("dateTime") or fim.get("date"),
        "link": evento.get("htmlLink"),
        "descricao": evento.get("description") or "",
        "local": evento.get("location") or "",
    }
    if evento.get("recurrence") is not None:
        resumo["recurrence"] = evento["recurrence"]
    if meta:
        resumo["meta"] = meta
    if privado.get("concluido") == "true":
        resumo["concluido"] = True
        tempo = str(privado.get("tempo_gasto_minutos") or "")
        if tempo.isdigit():
            resumo["tempo_gasto_minutos"] = int(tempo)
    return resumo


def _momento_google(valor: dict[str, Any]) -> datetime:
    """Início/fim de um evento do Google com horário (não de dia inteiro)."""
    bruto = valor.get("dateTime")
    if not bruto:
        raise ValueError("Mudar o horário de uma série de dia inteiro não é suportado.")
    momento = datetime.fromisoformat(bruto.replace("Z", "+00:00"))
    return momento if momento.tzinfo else momento.replace(tzinfo=config.FUSO)


def _horario_google(momento: datetime, fuso: str | None) -> dict[str, str]:
    return {"dateTime": momento.isoformat(), "timeZone": fuso or str(config.FUSO)}


def _sem_horario(alteracoes: dict[str, Any]) -> dict[str, Any]:
    return {campo: valor for campo, valor in alteracoes.items() if campo not in ("start", "end")}


def _deslocar_serie(serie: dict[str, Any], pedido: PedidoEdicao) -> dict[str, Any]:
    """Novo início/fim da série: o mesmo deslocamento e a nova duração da ocorrência."""
    deslocamento = pedido.inicio - pedido.inicio_ocorrencia
    inicio = _momento_google(serie.get("start", {})) + deslocamento
    fuso = serie.get("start", {}).get("timeZone")
    return {"start": _horario_google(inicio, fuso),
            "end": _horario_google(inicio + (pedido.fim - pedido.inicio), fuso)}


def _editar_serie(servico, pedido: PedidoEdicao, alteracoes: dict[str, Any]) -> dict[str, Any]:
    """Escopo "todas" ou "esta_e_seguintes". Devolve a série alterada ou a nova série."""
    from destrava.tools.excluir import _truncar_recurrence

    serie = obter_evento(servico, pedido.id)
    if serie.get("status") == "cancelled":
        raise LookupError("Este evento foi excluído.")
    if (pedido.inicio is not None and pedido.inicio <= datetime.now(config.FUSO)
            and pedido.inicio != pedido.inicio_ocorrencia):
        raise ValueError("Não é permitido mover eventos para o passado.")
    corpo = _sem_horario(alteracoes)

    recorrencia = serie.get("recurrence") or []
    truncada = None
    if pedido.escopo == "esta_e_seguintes":
        truncada = _truncar_recurrence(recorrencia, pedido.inicio_original, serie.get("start"))
        if not any(linha.upper().startswith("RRULE") for linha in truncada):
            truncada = None  # é a primeira ocorrência: "esta e as seguintes" = a série toda

    if truncada is None:
        if pedido.inicio is not None:
            corpo.update(_deslocar_serie(serie, pedido))
        return atualizar_evento(servico, pedido.id, corpo) if corpo else serie

    # Nova série a partir da ocorrência, com os dados da original e as alterações.
    nova = {campo: serie[campo] for campo in (
        "summary", "description", "location", "colorId", "reminders",
        "transparency", "visibility", "extendedProperties",
    ) if campo in serie}
    nova["recurrence"] = recorrencia
    nova.update(corpo)
    fuso = serie.get("start", {}).get("timeZone")
    if pedido.inicio is not None:
        inicio, fim = pedido.inicio, pedido.fim
    else:
        inicio = pedido.inicio_ocorrencia or datetime.fromisoformat(
            pedido.inicio_original.replace("Z", "+00:00")).astimezone(config.FUSO)
        fim = pedido.fim_ocorrencia or inicio + (
            _momento_google(serie.get("end", {})) - _momento_google(serie.get("start", {})))
    nova["start"] = _horario_google(inicio, fuso)
    nova["end"] = _horario_google(fim, fuso)
    criada = inserir_evento(servico, nova)
    try:
        atualizar_evento(servico, pedido.id, {"recurrence": truncada})
    except Exception:
        # Sem encerrar a série antiga, a nova duplicaria as ocorrências.
        excluir_evento(servico, criada["id"])
        raise
    return criada


class AgenteEditar:
    """Agente responsável por editar eventos no Google Calendar."""

    def __init__(self, servico=None):
        # Permite injetar um serviço falso nos testes.
        self._servico = servico

    def _service(self):
        return self._servico or get_service([config.ESCOPO_CALENDARIO])

    def executar_json(self, entrada: dict | str) -> dict:
        """Recebe o pedido em JSON, altera o evento e devolve JSON (sem LLM).

        Returns:
            Mesmo formato dos outros agentes. Sucesso: acao "evento_editado" e
            dados {"evento": {...}}. Erro: status "erro" e erro {tipo, mensagem}.
        """
        fluxo = Fluxo(
            inicio=Etapa(etapa="validacao"),
            meio=Etapa(etapa="google_calendar"),
            fim=Etapa(etapa="conferencia"),
        )

        # 1. INÍCIO: valida o pedido.
        try:
            if isinstance(entrada, str):
                pedido = PedidoEdicao.model_validate_json(entrada)
            else:
                pedido = PedidoEdicao.model_validate(entrada)
        except ValidationError as erro:
            fluxo.inicio.status = "erro"
            mensagens = [
                detalhe["msg"].removeprefix("Value error, ")
                for detalhe in erro.errors(include_url=False, include_context=False)
            ]
            return RespostaAgente(
                status="erro",
                acao="evento_nao_editado",
                fluxo=fluxo,
                erro=ErroInfo(tipo="ValidationError", mensagem=" ".join(dict.fromkeys(mensagens))),
            ).model_dump(mode="json")

        alteracoes = montar_alteracoes(pedido)
        fluxo.inicio.status = "ok"
        fluxo.inicio.detalhe = {"evento_id": pedido.id, "campos": sorted(alteracoes)}
        if pedido.escopo:
            fluxo.inicio.detalhe["escopo"] = pedido.escopo

        # 2. MEIO: confere que o evento existe e aplica o PATCH.
        try:
            servico = self._service()
            if pedido.escopo in ("todas", "esta_e_seguintes"):
                atualizado = _editar_serie(servico, pedido, alteracoes)
            else:
                atual = obter_evento(servico, pedido.id)
                if atual.get("status") == "cancelled":
                    raise LookupError("Este evento foi excluído.")
                if _move_para_o_passado(pedido, atual):
                    raise ValueError("Não é permitido mover eventos para o passado.")
                atualizado = atualizar_evento(servico, pedido.id, alteracoes) if alteracoes else atual
        except Exception as erro:
            fluxo.meio.status = "erro"
            return RespostaAgente(
                status="erro",
                acao="evento_nao_editado",
                fluxo=fluxo,
                erro=ErroInfo(tipo=type(erro).__name__, mensagem=str(erro)),
            ).model_dump(mode="json")

        fluxo.meio.status = "ok"
        fluxo.meio.detalhe = {"evento_id": atualizado.get("id")}

        evento = evento_resumido(atualizado)
        periodo = None
        try:
            inicio = datetime.fromisoformat(str(evento["inicio"]).replace("Z", "+00:00"))
            fim = datetime.fromisoformat(str(evento["fim"]).replace("Z", "+00:00"))
            periodo = Periodo(inicio=inicio, fim=fim, duracao_minutos=(fim - inicio).total_seconds() / 60)
        except (TypeError, ValueError):
            pass

        # 3. FIM: confere se o horário devolvido é o pedido.
        fluxo.fim.status = "ok"
        if pedido.inicio is not None and periodo is not None and pedido.escopo != "todas":
            fluxo.fim.detalhe = {
                "periodo_confere": periodo.inicio == pedido.inicio and periodo.fim == pedido.fim
            }

        return RespostaAgente(
            status="sucesso",
            acao="evento_editado",
            periodo=periodo,
            dados={"evento": evento},
            fluxo=fluxo,
        ).model_dump(mode="json")
