"""Supervisor do Destrava: interpreta, valida, coordena e solicita confirmação.
"""

from datetime import date, datetime, time, timedelta
from typing import Callable, Literal
import re
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from destrava.tools.criar import AgenteCriar
from destrava.tools.editar import AgenteEditar, PedidoEdicao
from destrava.tools.excluir import AgenteExcluir
from destrava.agents.planejador import PedidoNaoEntendido
from destrava.tools.visualizar import AgenteVisualizar
from destrava.core import config, horarios_fixos
from destrava.core.intencao import classificar_confirmacao, consulta_agenda, pede_projeto
from destrava.core.llm_client import ErroLLM, extrair_json, perguntar
from destrava.core.models import Bloco, PedidoCriacao, PedidoVisualizacao
from destrava.core.horario import tem_numero_negativo
from destrava.core.prazo import interpretar_prazo
from destrava.core.dependencias import com_lista_de_dependencias, validar_dependencias
from destrava.core.encaixe_pomodoro import encaixar_tarefas_pomodoro, SemEspacoPomodoro, calcular_deficit_minimo, periodo_acordado
from destrava.prompts.supervisor import PROMPT_SUPERVISOR
from destrava.core.agenda_engine import (
    bloco_bloqueia,
    calcular_livres_com_excecoes
)

class InterpretacaoSupervisor(BaseModel):
    acao: Literal["visualizar", "criar", "editar", "excluir", "planejar", "esclarecer", "fora_escopo"]
    dados: dict | None = None
    pergunta: str | None = None


class TarefaPlanejador(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    etapa: int = Field(ge=0)
    titulo: str = Field(min_length=1)
    # Campos que o Planejador também devolve (POST /projetos). São opcionais:
    # o encaixe na agenda usa só etapa e título.
    objetivo: str | None = None
    entregaveis: str | None = None
    demonstracao: str | None = None
    # Etapas que precisam terminar antes desta (o usuário edita no card do plano).
    dependencias: list[int] | None = None
    # Formato antigo (uma etapa, 0 = nenhuma): convertido para "dependencias".
    dependencia: int | None = None
    story_points: int | None = None
    # Devolvido pelo POST /projetos (story_points x 60); o encaixe recalcula.
    tempo_estimado_minutos: int | float | None = None


class RespostaPlanejador(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tarefas: list[TarefaPlanejador] = Field(min_length=1)


def _formatar_horarios(resposta: dict) -> str:
    dados = resposta["dados"]
    livres = dados["livres"]
    if not livres:
        minimo = round(config.DURACAO_MINIMA_LIVRE.total_seconds() / 60)
        return f"Não encontrei horários livres (de pelo menos {minimo} min) no período consultado."

    minutos = round(float(dados["total_minutos_livres"]))
    horas, resto = divmod(minutos, 60)
    linhas = [f"Você tem {horas}h{resto:02d}min livres no período consultado:"]
    for bloco in livres:
        inicio = datetime.fromisoformat(bloco["inicio"])
        fim = datetime.fromisoformat(bloco["fim"])
        if inicio.date() == fim.date():
            linhas.append(f"- {inicio:%d/%m}, das {inicio:%H:%M} às {fim:%H:%M}")
        else:
            linhas.append(f"- {inicio:%d/%m %H:%M} até {fim:%d/%m %H:%M}")
    return "\n".join(linhas)


def _formatar_eventos(resposta: dict) -> tuple[str, list[dict]]:
    dados = resposta.get("dados")
    ocupados = dados.get("ocupados") if isinstance(dados, dict) else None
    if not isinstance(ocupados, list):
        raise ValueError("O Visualizar não retornou uma lista válida de eventos.")

    eventos = [
        evento for evento in ocupados
        if isinstance(evento, dict) and evento.get("tipo") in ("evento", "dia_inteiro")
    ]
    if not eventos:
        return "Não encontrei eventos marcados no período consultado.", []

    linhas = ["Seus eventos marcados no período:"]
    for evento in eventos:
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        titulo = evento.get("titulo") or "Evento sem título"
        if evento.get("tipo") == "dia_inteiro":
            horario = "dia inteiro"
        elif inicio.date() == fim.date():
            horario = f"das {inicio:%H:%M} às {fim:%H:%M}"
        else:
            horario = f"{inicio:%d/%m %H:%M} até {fim:%d/%m %H:%M}"
        linhas.append(f"- {titulo}: {inicio:%d/%m/%Y}, {horario}")
    return "\n".join(linhas), eventos


def _formatar_conflitos(resposta: dict) -> tuple[str, list[dict]]:
    dados = resposta.get("dados")
    if not isinstance(dados, dict):
        raise ValueError("O Visualizar não retornou dados válidos.")
    conflitos = dados.get("conflitos")
    ocupados = dados.get("ocupados")
    if not isinstance(conflitos, list) or not isinstance(ocupados, list):
        raise ValueError("O Visualizar não retornou conflitos e eventos válidos.")

    eventos_por_id = {
        evento["id"]: evento
        for evento in ocupados
        if isinstance(evento, dict)
        and evento.get("tipo") in ("evento", "dia_inteiro")
        and isinstance(evento.get("id"), str)
    }
    if not conflitos:
        return "Não encontrei eventos em conflito no período consultado.", []

    linhas = ["Eventos em conflito no período:"]
    conflitos_formatados = []
    for conflito in conflitos:
        if not isinstance(conflito, dict):
            raise ValueError("O Visualizar retornou um conflito inválido.")
        ids = conflito.get("ids_eventos")
        if not isinstance(ids, list) or len(ids) < 2:
            raise ValueError("O Visualizar retornou IDs de conflito inválidos.")

        envolvidos = []
        for id_evento in ids:
            evento = eventos_por_id.get(id_evento)
            if evento is None:
                raise ValueError("Não foi possível identificar todos os eventos em conflito.")
            envolvidos.append(evento)

        inicio = datetime.fromisoformat(conflito["inicio_sobreposicao"])
        fim = datetime.fromisoformat(conflito["fim_sobreposicao"])
        nomes = " e ".join(evento.get("titulo") or "Evento sem título" for evento in envolvidos)
        if inicio.date() == fim.date():
            intervalo = f"{inicio:%d/%m/%Y}, das {inicio:%H:%M} às {fim:%H:%M}"
        else:
            intervalo = f"{inicio:%d/%m/%Y %H:%M} até {fim:%d/%m/%Y %H:%M}"
        linhas.append(f"- {nomes}: sobreposição {intervalo}")
        conflitos_formatados.append({
            "inicio_sobreposicao": inicio.isoformat(),
            "fim_sobreposicao": fim.isoformat(),
            "eventos": envolvidos,
        })
    return "\n".join(linhas), conflitos_formatados


def _normalizar(texto: str) -> str:
    """Apenas para identificar datas/horários escritos pelo estudante."""
    letras = unicodedata.normalize("NFD", texto.casefold())
    return "".join(c for c in letras if unicodedata.category(c) != "Mn")


_DIAS_DA_SEMANA = ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")
_NOMES_DOS_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
                   "sexta-feira", "sábado", "domingo")
_DIA_CITADO = re.compile(
    r"(?:\b(?:na|no|nesta|neste|nessa|nesse|esta|este|essa|esse|proxima|proximo|para|pra|ate|de|da|do)\s+"
    r"(?:(?:proxima|proximo)\s+)?(segunda|terca|quarta|quinta|sexta|sabado|domingo)(?:[- ]feira)?"
    r"|\b(segunda|terca|quarta|quinta|sexta)[- ]feira"
    r"|\b(sexta|sabado|domingo))\b"
    # "a sexta reunião", "na segunda semana": ordinal, não é dia.
    r"(?!\s+(?:semana|reuniao|parte|etapa|vez|fase|aula|edicao|rodada|opcao|sessao)\b)"
)


def _data_do_dia_da_semana(texto: str, hoje: date) -> date | None:
    """Data do único dia da semana citado ("na sexta"); None se não der para saber.

    O próprio dia de hoje só vale com "que vem"/"próxima" (semana seguinte):
    sem isso é ambíguo, e o pedido continua exigindo a data.
    """
    dias = {next(g for g in achado.groups() if g) for achado in _DIA_CITADO.finditer(texto)}
    if len(dias) != 1:
        return None
    distancia = (_DIAS_DA_SEMANA.index(dias.pop()) - hoje.weekday()) % 7
    if distancia == 0:
        if not re.search(r"\b(que vem|proxim[oa])\b", texto):
            return None
        distancia = 7
    return hoje + timedelta(days=distancia)


def _data_do_pedido(texto: str, agora: datetime) -> tuple[date | None, str | None]:
    """Valida datas explícitas antes que a LLM possa alterá-las."""
    texto = _normalizar(texto)
    datas: list[date] = []
    formatos = (
        (r"(?<!\d)(\d{1,2})/(\d{1,2})/(\d{4})(?!\d)", "BR"),
        (r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)", "ISO"),
    )
    for padrao, formato in formatos:
        for achado in re.finditer(padrao, texto):
            partes = [int(p) for p in achado.groups()]
            dia, mes, ano = partes if formato == "BR" else partes[::-1]
            try:
                datas.append(date(ano, mes, dia))
            except ValueError:
                return None, f"A data {achado.group()} não existe. Informe uma data válida."

    # dd/mm sem ano: a próxima vez que a data acontece. Sem "dia/em/no/para", o mês
    # precisa de dois dígitos (para "1/2 hora" ou "24/7" não virarem datas).
    sem_ano = (
        r"(?<![\d/])(\d{1,2})/(\d{2})(?![\d/])"
        r"|\b(?:dia|em|no|para|pra|data)\s+(\d{1,2})/(\d{1,2})(?![\d/])"
    )
    for achado in re.finditer(sem_ano, texto):
        dia, mes = (int(p) for p in achado.groups() if p)
        candidata = None
        for ano in (agora.year, agora.year + 1):
            try:
                candidata = date(ano, mes, dia)
            except ValueError:
                continue
            if candidata >= agora.date():
                break
        if candidata is None:
            return None, f"A data {dia:02d}/{mes:02d} não existe. Informe uma data válida."
        datas.append(candidata)

    if re.search(r"\bdepois de amanha\b", texto):
        datas.append(agora.date() + timedelta(days=2))
        texto = re.sub(r"\bdepois de amanha\b", "", texto)
    if re.search(r"\bamanha\b", texto):
        datas.append(agora.date() + timedelta(days=1))
    if re.search(r"\bhoje\b", texto):
        datas.append(agora.date())

    if not datas:
        do_dia_da_semana = _data_do_dia_da_semana(texto, agora.date())
        if do_dia_da_semana:
            datas.append(do_dia_da_semana)

    if len(set(datas)) > 1:
        return None, "Foram informadas datas diferentes. Envie um novo pedido completo."
    return (datas[0] if datas else None), None


def _calendario_para_o_prompt(agora: datetime) -> str:
    """Data atual e as datas relativas já calculadas (o LLM erra essa conta)."""
    hoje = agora.date()
    relativas = (f"hoje = {hoje.isoformat()}; amanhã = {(hoje + timedelta(days=1)).isoformat()}; "
                 f"depois de amanhã = {(hoje + timedelta(days=2)).isoformat()}")
    proximos = []
    for n in range(1, 8):
        dia = agora.date() + timedelta(days=n)
        proximos.append(f"{_NOMES_DOS_DIAS[dia.weekday()]} = {dia.isoformat()}")
    return (f"{agora.isoformat(timespec='seconds')} ({_NOMES_DOS_DIAS[agora.weekday()]})\n"
            f"{relativas}\n"
            f"Próximos dias: {'; '.join(proximos)}")


# Palavras que indicam um período maior que o dia citado.
_FALA_DE_INTERVALO = r"\b(semanas?|mes|meses|dias|entre|ate|proximos|proximas|a partir)\b"


def _consulta_do_dia(pedido: str, agora: datetime) -> dict | None:
    """Período do dia inteiro quando o texto cita exatamente um dia."""
    data, erro = _data_do_pedido(pedido, agora)
    if erro or data is None or re.search(_FALA_DE_INTERVALO, _normalizar(pedido)):
        return None
    inicio = datetime.combine(data, time.min, tzinfo=config.FUSO)
    return {"inicio": inicio.isoformat(), "fim": (inicio + timedelta(days=1)).isoformat()}


def _ajustar_data_da_consulta(
    pedido: str, periodo: PedidoVisualizacao, agora: datetime
) -> PedidoVisualizacao:
    """Se o texto cita UM dia e a LLM consultou outro, vale o dia do texto."""
    data, erro = _data_do_pedido(pedido, agora)
    if erro or data is None or re.search(_FALA_DE_INTERVALO, _normalizar(pedido)):
        return periodo
    if periodo.inicio.date() == data:
        return periodo
    deslocamento = data - periodo.inicio.date()
    return PedidoVisualizacao(
        inicio=periodo.inicio + deslocamento, fim=periodo.fim + deslocamento
    )


def _horario_acordado(inicio: datetime, fim: datetime) -> bool:
    """Proteção adicional ao cálculo de sono existente no agenda_engine.py."""
    inicio = inicio.astimezone(config.FUSO)
    fim = fim.astimezone(config.FUSO)
    # O evento cabe inteiro num período acordado (do perfil do usuário). Quem
    # dorme depois da meia-noite ainda está no período do dia anterior.
    for dia in (inicio.date() - timedelta(days=1), inicio.date()):
        acordar, dormir = periodo_acordado(dia)
        if acordar <= inicio and fim <= dormir:
            return True
    return False


def _horarios_do_cartao(valores: dict) -> tuple[datetime, datetime]:
    """Início e fim enviados pelo cartão de confirmação ("2026-12-03T14:00"), no fuso do projeto."""
    try:
        inicio = datetime.fromisoformat(str(valores["inicio"]))
        fim = datetime.fromisoformat(str(valores["fim"]))
    except (KeyError, TypeError, ValueError) as erro:
        raise ValueError("Informe dia e horário válidos.") from erro
    inicio = inicio.replace(tzinfo=config.FUSO) if inicio.tzinfo is None else inicio.astimezone(config.FUSO)
    fim = fim.replace(tzinfo=config.FUSO) if fim.tzinfo is None else fim.astimezone(config.FUSO)
    if fim <= inicio:
        raise ValueError("O fim deve ser depois do início.")
    return inicio, fim


def _texto_sobreposicoes(sobreposicoes: list[dict]) -> str:
    """"Esse horário se sobrepõe a 'Reunião' (03/12, 10:00-11:00)."""
    itens = []
    for evento in sobreposicoes:
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        fixo = ", horário fixo que não está no Google Agenda" if evento.get("fixo") else ""
        itens.append(f"'{evento['titulo']}' ({inicio:%d/%m}, {inicio:%H:%M}-{fim:%H:%M}{fixo})")
    return f"Atenção: esse horário se sobrepõe a {', '.join(itens)}."


def _cartao_da_operacao(operacao: dict) -> dict:
    """Cartão de edição/exclusão: o evento e, se a edição muda o horário, o novo dia e horário.

    Edição sem mudança de horário (só título, descrição ou local) não tem campos de data.
    """
    evento = operacao["evento"]
    cartao = {"acao": operacao["acao"],
              "evento": {campo: evento.get(campo) for campo in ("titulo", "inicio", "fim")}}
    if operacao["acao"] == "editar":
        entrada = operacao["entrada"]
        if "inicio" in entrada:
            cartao["inicio"] = entrada["inicio"]
            cartao["fim"] = entrada["fim"]
            cartao["sobreposicoes"] = operacao.get("sobreposicoes") or []
        cartao["alteracoes"] = {campo: entrada[campo] for campo in ("titulo", "descricao", "local")
                                if campo in entrada}
    return cartao


_NOME_DO_PRAZO = {"tranquilo": "TRANQUILO", "corrido": "CORRIDO", "impossivel": "IMPOSSÍVEL"}


def _prazo_em_texto(classificacao) -> str:
    return _NOME_DO_PRAZO.get(str(classificacao), str(classificacao).upper())


_SIGLAS_DOS_DIAS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")


def _dias_inteiros_por_dia(blocos: list[dict]) -> list[dict]:
    """Quebra cada evento de dia inteiro em pedaços de um dia (um por data).

    Uma viagem de três dias vira três pedaços, e o usuário pode liberar só
    alguns deles. Cada pedaço guarda o id do evento, que é o que
    verificar_disponibilidade compara em ``dias_autorizados``.
    """
    pedacos = []
    for bloco in blocos:
        inicio = datetime.fromisoformat(str(bloco["inicio"])).astimezone(config.FUSO)
        fim = datetime.fromisoformat(str(bloco["fim"])).astimezone(config.FUSO)
        dia = inicio.date()
        while datetime.combine(dia, time.min, tzinfo=config.FUSO) < fim:
            comeco = max(inicio, datetime.combine(dia, time.min, tzinfo=config.FUSO))
            termino = min(fim, datetime.combine(dia + timedelta(days=1), time.min, tzinfo=config.FUSO))
            if comeco < termino:
                pedacos.append({
                    "id": bloco.get("id"),
                    "titulo": bloco.get("titulo") or "Evento de dia inteiro",
                    "inicio": comeco.isoformat(),
                    "fim": termino.isoformat(),
                    "data": dia.isoformat(),
                })
            dia += timedelta(days=1)
    return pedacos


def _resumo_dos_dias(pedacos: list[dict]) -> list[dict]:
    """Um item por data ocupada, com os títulos dos eventos de dia inteiro."""
    por_data: dict[str, list[str]] = {}
    for pedaco in pedacos:
        titulos = por_data.setdefault(pedaco["data"], [])
        if pedaco["titulo"] not in titulos:
            titulos.append(pedaco["titulo"])
    return [
        {
            "data": data,
            "dia_semana": _SIGLAS_DOS_DIAS[date.fromisoformat(data).weekday()],
            "eventos": titulos,
        }
        for data, titulos in sorted(por_data.items())
    ]


def _texto_dos_dias(resumo: list[dict]) -> str:
    """"**seg 08/12** (Viagem) e **ter 09/12** (Viagem)"."""
    partes = [
        f"**{dia['dia_semana']} {date.fromisoformat(dia['data']):%d/%m}** ({', '.join(dia['eventos'])})"
        for dia in resumo
    ]
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " e " + partes[-1]


def _aviso_dia_inteiro(resumo: list[dict]) -> str:
    plural = len(resumo) > 1
    return (
        f"⚠️ {'Os dias' if plural else 'O dia'} {_texto_dos_dias(resumo)} "
        f"{'estão marcados' if plural else 'está marcado'} como **ocupado o dia inteiro** "
        "na sua agenda."
    )


class AgenteSupervisor:
    def __init__(
        self,
        visualizador: AgenteVisualizar | None = None,
        criador: AgenteCriar | None = None,
        consultar_llm: Callable[[str], str] | None = None,
        planejador=None,
        editor: AgenteEditar | None = None,
        excluidor: AgenteExcluir | None = None,
    ):
        self.visualizador = visualizador if visualizador is not None else AgenteVisualizar()
        self.criador = criador if criador is not None else AgenteCriar()
        self.editor = editor if editor is not None else AgenteEditar()
        self.excluidor = excluidor if excluidor is not None else AgenteExcluir()
        self.consultar_llm = consultar_llm if consultar_llm is not None else perguntar
        self.planejador = planejador
        # Apenas estados de confirmação; não guardamos pedidos incompletos.
        self.evento_pendente = None
        self.cronograma_pendente = None
        self.operacao_pendente = None
        self.consulta_pendente = None
        # Edição/exclusão no chat: o evento a procurar (título, dia e hora),
        # confirmado no cartão antes da busca.
        self.busca_pendente = None
        # Sobreposições já mostradas no cartão do evento pendente (a pessoa decidiu vê-las).
        self.sobreposicoes_mostradas: list[dict] = []
        # Chat web: a consulta e a busca do evento a editar/excluir também esperam
        # o cartão de confirmação (período, dia e hora editáveis). Fora dele
        # (CLI, testes), consulta e procura direto, como antes.
        self.confirmar_visualizacao = False
        self.autorizacao_dia_inteiro_pendente = None
        self.dias_inteiros_autorizados = []
        # Dias inteiros que o usuário aceitou ocupar com o evento avulso pendente.
        self.dias_inteiros_do_evento: list[dict] = []

    def _dias_inteiros_no_periodo(
        self, inicio: datetime, fim: datetime, ignorar_id: str | None = None
    ) -> list[dict]:
        """Pedaços (um por dia) dos eventos de dia inteiro ocupados que cruzam o período.

        Devolve [] se não houver nenhum ou se a agenda não puder ser consultada
        (aí quem chamou segue o fluxo normal, só com o aviso de sobreposição).
        """
        try:
            resposta = self.visualizador.executar_json(
                {"inicio": inicio.isoformat(), "fim": fim.isoformat()},
                incluir_ocupados=True,
            )
            ocupados = resposta["dados"]["ocupados"]
            if resposta.get("status") != "sucesso" or not isinstance(ocupados, list):
                return []
            blocos = [
                bloco for bloco in ocupados
                if isinstance(bloco, dict)
                and bloco.get("tipo") == "dia_inteiro"
                and bloco_bloqueia(bloco["tipo"], bloco.get("transparencia"))
                and not (ignorar_id and bloco.get("id") == ignorar_id)
            ]
            return [
                pedaco for pedaco in _dias_inteiros_por_dia(blocos)
                if datetime.fromisoformat(pedaco["inicio"]) < fim
                and datetime.fromisoformat(pedaco["fim"]) > inicio
            ]
        except Exception:
            return []

    def interpretar_prazo(self, texto: str) -> date | None:
        """Prazo de entrega escrito no pedido ("até amanhã", "tenho uma semana", "20/12")."""
        return interpretar_prazo(texto, datetime.now(config.FUSO))

    def receber_planejamento(self, prazo: str, tarefas: list | None = None) -> dict:
        """Recebe e valida as subtarefas devolvidas pelo Planejador.

        Valida as tarefas já geradas pelo POST /projetos.
        """

        if tarefas is None:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Informe a lista de tarefas."
            }

        try:
            data_prazo = date.fromisoformat(prazo)

            if data_prazo.isoformat() != prazo:
                raise ValueError()

        except (ValueError, TypeError):
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Informe o prazo no formato AAAA-MM-DD."
            }

        try:
            resposta = {"tarefas": tarefas}

            plano = RespostaPlanejador.model_validate(resposta)

            tarefas = sorted(
                plano.tarefas,
                key=lambda tarefa: tarefa.etapa
            )

            if any(not tarefa.titulo.strip() for tarefa in tarefas):
                raise ValueError("Existe uma tarefa com título vazio.")

            tarefas = [com_lista_de_dependencias(tarefa.model_dump(exclude_none=True)) for tarefa in tarefas]
            # Só etapas anteriores: o encaixe nunca espera por uma etapa que vem depois.
            validar_dependencias(tarefas)

        except (ValidationError, ValueError, TypeError) as erro:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": f"Resposta inválida do Planejador: {erro}"
            }

        except Exception as erro:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": f"Falha ao executar o Planejador: {erro}"
            }

        return {
            "status": "sucesso",
            "acao": "planejar",
            "mensagem": f"Recebi {len(tarefas)} tarefas do Planejador.",
            "dados": {
                "prazo": prazo,
                "tarefas": tarefas
            }
        }

        
    def consultar_periodos_projeto(self, prazo: str, tarefas: list | None = None) -> dict:
        """Recebe as tarefas e consulta os horários livres até o prazo."""

        # 1. Recebe e valida as tarefas do Planejador.
        planejamento = self.receber_planejamento(prazo, tarefas)

        if planejamento["status"] != "sucesso":
            return planejamento

        # 2. Define o período da consulta.
        inicio = datetime.now(config.FUSO)

        data_prazo = date.fromisoformat(prazo)

        # Inclui todo o dia do prazo.
        fim = datetime.combine(
            data_prazo + timedelta(days=1),
            time.min,
            tzinfo=config.FUSO
        )

        if fim <= inicio:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "O prazo do projeto já passou."
            }

        # 3. Monta o JSON esperado pelo Agente Visualizar.
        pedido_visualizacao = {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat()
        }

        # 4. Solicita os horários livres.
        try:
            resposta = self.visualizador.executar_json(
                pedido_visualizacao,
                incluir_ocupados=True
            )

        except Exception as erro:
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": f"Falha ao consultar a agenda: {erro}"
            }

        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": "Não foi possível consultar os horários livres.",
                "erro": resposta.get("erro") if isinstance(resposta, dict) else None
            }

        dados = resposta.get("dados")

        if not isinstance(dados, dict) or not isinstance(dados.get("livres"), list):
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": "O Visualizar retornou dados inválidos."
            }
        try:
            if not isinstance(dados.get("ocupados"), list):
                raise ValueError("Lista de eventos ocupados inválida.")

            ocupados = [
                Bloco(**evento)
                for evento in dados["ocupados"]
            ]

            dias_ocupados = [
                bloco
                for bloco in ocupados
                if bloco.tipo == "dia_inteiro"
                and bloco_bloqueia(bloco.tipo, bloco.transparencia)
            ]

            ids_ignorados = {
                bloco.id
                for bloco in dias_ocupados
                if bloco.id
            }

            livres_alternativos = dados["livres"]

            if ids_ignorados:
                livres_alternativos = [
                    livre.model_dump(mode="json")
                    for livre in calcular_livres_com_excecoes(
                        ocupados,
                        inicio,
                        fim,
                        ids_ignorados
                    )
                ]

        except (ValueError, TypeError, KeyError) as erro:
            return {
                "status": "erro",
                "acao": "visualizar",
                "mensagem": f"Falha ao calcular disponibilidade: {erro}"
            }

        # 5. Junta as tarefas e os períodos livres.
        return {
            "status": "sucesso",
            "acao": "planejar",
            "mensagem": "Tarefas e horários livres recebidos com sucesso.",
            "periodo": resposta.get("periodo"),
            "dados": {
                "prazo": prazo,
                "tarefas": planejamento["dados"]["tarefas"],
                "livres": dados["livres"],
                "total_minutos_livres": dados["total_minutos_livres"],
                "livres_alternativos": livres_alternativos,
                # Para recalcular os livres quando o usuário libera só alguns dias.
                "ocupados": [bloco.model_dump(mode="json") for bloco in ocupados],
                "inicio": inicio.isoformat(),
                "fim": fim.isoformat(),
                "dias_ocupados": [
                    bloco.model_dump(mode="json")
                    for bloco in dias_ocupados
                ]
            }
        }
    def preparar_agendamento(self, prazo: str, tarefas: list | None = None) -> dict:
        """Classifica o prazo e prepara a previa, sem criar eventos."""
        self.cronograma_pendente = None
        self.autorizacao_dia_inteiro_pendente = None
        self.dias_inteiros_autorizados = []
        if self.evento_pendente is not None:
            return {
                "status": "erro", "acao": "planejar",
                "mensagem": "Confirme ou cancele o evento individual pendente primeiro."
            }
        if self.operacao_pendente is not None:
            return {
                "status": "erro", "acao": "planejar",
                "mensagem": "Confirme ou cancele a alteração de evento pendente primeiro."
            }

        consulta = self.consultar_periodos_projeto(prazo, tarefas)
        if consulta.get("status") != "sucesso":
            return consulta

        tarefas = consulta["dados"]["tarefas"]
        livres = consulta["dados"]["livres"]
        dias_ocupados = consulta["dados"].get("dias_ocupados", [])

        agora = datetime.now(config.FUSO)

        resultado = self._classificar_cronograma(
            tarefas, livres, agora
        )

        if dias_ocupados:
            if "classificacao" not in resultado:
                return resultado

            resultado_alternativo = self._classificar_cronograma(
                tarefas, consulta["dados"]["livres_alternativos"], agora
            )
            if "classificacao" not in resultado_alternativo:
                return resultado_alternativo

            pedacos = _dias_inteiros_por_dia(dias_ocupados)
            self.autorizacao_dia_inteiro_pendente = {
                "original": resultado,
                "alternativo": resultado_alternativo,
                "dias_ocupados": dias_ocupados,
                "pedacos": pedacos,
                "tarefas": tarefas,
                "ocupados": consulta["dados"].get("ocupados", []),
                "inicio": consulta["dados"].get("inicio"),
                "fim": consulta["dados"].get("fim"),
            }

            return self._solicitar_autorizacao_dia_inteiro(
                resultado,
                resultado_alternativo,
                dias_ocupados,
                _resumo_dos_dias(pedacos),
            )

        if resultado["status"] == "confirmacao":
            self.cronograma_pendente = resultado["dados"]["eventos"]

        return resultado

    def _solicitar_autorizacao_dia_inteiro(
        self,
        original: dict,
        alternativo: dict,
        dias_ocupados: list,
        dias: list[dict] | None = None,
    ) -> dict:
        """Pergunta quais dias marcados como ocupados o dia inteiro podem receber etapas."""
        dias = dias if dias is not None else _resumo_dos_dias(_dias_inteiros_por_dia(dias_ocupados))
        classificacao_original = original["classificacao"]
        classificacao_alternativa = alternativo["classificacao"]

        mensagem = (
            f"{_aviso_dia_inteiro(dias)} Por padrão, não coloco etapas nesses dias.\n\n"
            f"- Respeitando {'esses dias' if len(dias) > 1 else 'esse dia'}: "
            f"prazo **{_prazo_em_texto(classificacao_original)}**.\n"
            f"- Liberando {'todos' if len(dias) > 1 else 'esse dia'}: "
            f"prazo **{_prazo_em_texto(classificacao_alternativa)}**.\n\n"
        )
        if classificacao_original == classificacao_alternativa:
            mensagem += "A classificação do prazo é a mesma nos dois casos.\n\n"
        mensagem += (
            "Escolha quais dias posso usar para as etapas."
            if len(dias) > 1
            else "Posso usar esse dia para as etapas?"
        )

        return {
            "status": "autorizacao_dia_inteiro",
            "acao": "planejar",
            "mensagem": mensagem,
            "dados": {
                "classificacao_original": classificacao_original,
                "classificacao_alternativa": classificacao_alternativa,
                "dias": dias,
                "dias_ocupados": dias_ocupados,
            },
        }

    def _classificar_cronograma(
        self,
        tarefas: list,
        livres: list,
        agora: datetime
    ) -> dict:
        """Classifica o prazo com base nas tarefas e nos horários livres."""

        try:
            try:
                eventos, detalhes = encaixar_tarefas_pomodoro(
                    tarefas, livres, agora=agora,
                )
                classificacao = "tranquilo"
            except SemEspacoPomodoro:
                # Recalcula TODAS as tarefas sem Pomodoro, nao apenas as que faltaram.
                try:
                    eventos, detalhes = encaixar_tarefas_pomodoro(
                        tarefas, livres, agora=agora, usar_pomodoro=False,
                    )
                    classificacao = "corrido"
                except SemEspacoPomodoro:
                    deficit = calcular_deficit_minimo(
                        tarefas, livres, agora=agora,
                    )
                    if deficit:
                        motivo = (f"Faltam pelo menos {deficit} minutos de "
                                  "capacidade, mantendo 2h livres por dia.")
                    else:
                        motivo = ("A soma dos minutos seria suficiente, mas "
                                  "as janelas livres nao comportam todas as tarefas.")
                    return {
                        "status": "erro", "acao": "planejar",
                        "classificacao": "impossivel",
                        "mensagem": ("Prazo IMPOSSIVEL: as tarefas nao cabem "
                                     "ate a data limite, nem sem Pomodoro. " + motivo +
                                     " Nenhum evento foi criado."),
                        "dados": {
                            "classificacao": "impossivel",
                            "minutos_faltantes_minimos": deficit,
                            "eventos": [],
                        },
                    }
        except (ValueError, KeyError, TypeError) as erro:
            return {"status": "erro", "acao": "planejar", "mensagem": str(erro)}

        if classificacao == "tranquilo":
            mensagem = ("Prazo TRANQUILO: todas as tarefas cabem com Pomodoro "
                        "e com a reserva diaria de 2h. Confira a previa e "
                        "responda 'sim' ou 'nao'.")
        else:
            mensagem = ("Prazo CORRIDO: com Pomodoro nao coube. "
                        "Todas as tarefas foram reorganizadas SEM Pomodoro, "
                        "mantendo 2h livres por dia. Confira a previa e "
                        "responda 'sim' ou 'nao'.")
        return {
            "status": "confirmacao", "acao": "planejar",
            "classificacao": classificacao,
            "mensagem": mensagem,
            "dados": {
                "classificacao": classificacao,
                "eventos": eventos,
                "pomodoros": detalhes,
            },
        }
    def confirmar_autorizacao_dia_inteiro(
        self,
        autorizado: bool,
        dias: list[str] | None = None,
    ) -> dict:
        """Resposta à pergunta dos dias inteiros.

        ``autorizado=False`` respeita todos os dias. ``autorizado=True`` libera os
        dias de ``dias`` (datas AAAA-MM-DD) ou, sem a lista, todos eles. Se a
        escolha mudar a classificação do prazo, a prévia vem com
        ``prazo_alterado`` e uma mensagem pedindo para o usuário revisar.
        """
        pendencia = self.autorizacao_dia_inteiro_pendente

        if pendencia is None:
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Não existe autorização pendente."
            }

        if not isinstance(autorizado, bool):
            return {
                "status": "erro",
                "acao": "planejar",
                "mensagem": "Informe sim ou não."
            }

        pedacos = pendencia.get("pedacos") or _dias_inteiros_por_dia(pendencia["dias_ocupados"])
        datas_ocupadas = {pedaco["data"] for pedaco in pedacos}
        if not autorizado:
            liberadas: set[str] = set()
        elif dias is None:
            liberadas = datas_ocupadas
        else:
            liberadas = set(dias)
            if not liberadas <= datas_ocupadas:
                # A pergunta continua aberta: o usuário pode escolher de novo.
                return {
                    "status": "erro",
                    "acao": "planejar",
                    "mensagem": "Escolha apenas dias que estão marcados como ocupados."
                }

        self.autorizacao_dia_inteiro_pendente = None
        self.dias_inteiros_autorizados = []

        original = pendencia["original"]
        if not liberadas:
            resultado = original
        elif liberadas == datas_ocupadas:
            resultado = pendencia["alternativo"]
        else:
            resultado = self._classificar_cronograma(
                pendencia["tarefas"],
                self._livres_liberando(pendencia, liberadas),
                datetime.now(config.FUSO),
            )

        if resultado["status"] == "confirmacao":
            self.dias_inteiros_autorizados = [
                pedaco for pedaco in pedacos
                if pedaco["id"] and pedaco["data"] in liberadas
            ]
            self.cronograma_pendente = resultado["dados"]["eventos"]

        resultado = {
            **resultado,
            "dados": {**(resultado.get("dados") or {}), "dias_liberados": sorted(liberadas)},
        }
        classificacao = resultado.get("classificacao")
        classificacao_original = original.get("classificacao")
        if liberadas and classificacao and classificacao != classificacao_original:
            liberados = [dia for dia in _resumo_dos_dias(pedacos) if dia["data"] in liberadas]
            resultado["prazo_alterado"] = True
            resultado["classificacao_original"] = classificacao_original
            resultado["mensagem"] = (
                f"⚠️ **O prazo mudou.** Liberando {_texto_dos_dias(liberados)}, ele passa de "
                f"**{_prazo_em_texto(classificacao_original)}** para **{_prazo_em_texto(classificacao)}**. "
                "Revise as etapas abaixo e confirme só se tiver certeza de que quer "
                "trabalhar nesses dias.\n\n" + resultado["mensagem"]
            )
        return resultado

    def simular_dias_inteiros(self, dias: list[str]) -> dict:
        """Classificação do prazo liberando só ``dias``, sem responder à pergunta.

        É o que o cartão mostra a cada clique. Nada muda no Supervisor: a
        pergunta continua aberta e nenhum cronograma fica pendente.
        """
        pendencia = self.autorizacao_dia_inteiro_pendente
        if pendencia is None:
            return {"status": "erro", "acao": "planejar", "mensagem": "Não existe autorização pendente."}

        pedacos = pendencia.get("pedacos") or _dias_inteiros_por_dia(pendencia["dias_ocupados"])
        datas_ocupadas = {pedaco["data"] for pedaco in pedacos}
        liberadas = set(dias)
        if not liberadas <= datas_ocupadas:
            return {"status": "erro", "acao": "planejar",
                    "mensagem": "Escolha apenas dias que estão marcados como ocupados."}

        if not liberadas:
            classificacao = pendencia["original"].get("classificacao")
        elif liberadas == datas_ocupadas:
            classificacao = pendencia["alternativo"].get("classificacao")
        else:
            # Cada combinação é calculada uma vez por pergunta.
            simuladas = pendencia.setdefault("simuladas", {})
            chave = ",".join(sorted(liberadas))
            if chave not in simuladas:
                resultado = self._classificar_cronograma(
                    pendencia["tarefas"],
                    self._livres_liberando(pendencia, liberadas),
                    datetime.now(config.FUSO),
                )
                simuladas[chave] = resultado.get("classificacao")
            classificacao = simuladas[chave]

        if classificacao is None:
            return {"status": "erro", "acao": "planejar", "mensagem": "Não consegui calcular o prazo."}
        return {
            "status": "sucesso", "acao": "planejar",
            "classificacao": classificacao,
            "prazo_alterado": classificacao != pendencia["original"].get("classificacao"),
            "dias_liberados": sorted(liberadas),
        }

    def _livres_liberando(self, pendencia: dict, liberadas: set[str]) -> list[dict]:
        """Horários livres do projeto com só os dias de ``liberadas`` desbloqueados."""
        inicio = datetime.fromisoformat(pendencia["inicio"])
        fim = datetime.fromisoformat(pendencia["fim"])
        blocos = []
        for bloco in pendencia["ocupados"]:
            if bloco.get("tipo") != "dia_inteiro":
                blocos.append(Bloco(**bloco))
                continue
            # O evento de dia inteiro continua ocupando os dias que não foram liberados.
            for pedaco in _dias_inteiros_por_dia([bloco]):
                if pedaco["data"] not in liberadas:
                    blocos.append(Bloco(**{**bloco, "inicio": pedaco["inicio"], "fim": pedaco["fim"]}))
        return [
            livre.model_dump(mode="json")
            for livre in calcular_livres_com_excecoes(blocos, inicio, fim, set())
        ]

    def confirmar_agendamento(self, confirmado: bool) -> dict:
        """Cria o cronograma somente com confirmação explícita."""
        eventos = self.cronograma_pendente
        if eventos is None:
            return {"status": "erro", "acao": "planejar", "mensagem": "Não existe cronograma aguardando confirmação."}

        # Apaga a pendência: outro 'sim' não pode repetir a criação.
        self.cronograma_pendente = None
        dias_autorizados = self.dias_inteiros_autorizados

        self.dias_inteiros_autorizados = []

        opcoes = {}

        if dias_autorizados:
            opcoes["dias_autorizados"] = dias_autorizados

        if not confirmado:
            return {"status": "cancelado", "acao": "planejar", "mensagem": "Cancelado. Nenhum evento foi criado."}

        # Etapas de projeto nunca ocupam um horário fixo (o perfil pode ter mudado
        # depois da prévia): nesse caso nada é criado.
        for evento in eventos:
            fixos = horarios_fixos.sobrepostos(datetime.fromisoformat(evento["inicio"]),
                                               datetime.fromisoformat(evento["fim"]))
            if fixos:
                return {
                    "status": "erro", "acao": "planejar",
                    "mensagem": (f"O horário de '{evento['titulo']}' cai no seu horário fixo "
                                 f"'{fixos[0]['titulo']}'. Nenhum evento foi criado. Peça o planejamento de novo."),
                }

        # Checa TODOS os horários antes de criar o primeiro evento.
        for evento in eventos:
            if not self.verificar_disponibilidade(evento, **opcoes):
                return {
                    "status": "erro", "acao": "planejar",
                    "mensagem": f"O horário de '{evento['titulo']}' não está mais livre. Nenhum evento foi criado."
                }

        criados = []
        for evento in eventos:
            # Também verifica imediatamente antes de cada criação.
            if not self.verificar_disponibilidade(evento, **opcoes):
                return {
                    "status": "parcial" if criados else "erro",
                    "acao": "planejar",
                    "mensagem": "A disponibilidade mudou durante o agendamento. Confira a agenda antes de tentar novamente.",
                    "dados": {"eventos_criados": criados}
                }

            try:
                resposta = self.criador.executar_json(evento)
            except Exception as erro:
                return {
                    "status": "parcial" if criados else "erro",
                    "acao": "planejar",
                    "mensagem": f"Falha ao criar evento: {erro}. Confira a agenda antes de tentar novamente.",
                    "dados": {"eventos_criados": criados}
                }

            if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
                return {
                    "status": "parcial" if criados else "erro",
                    "acao": "planejar",
                    "mensagem": "O Google não confirmou uma das criações. Confira a agenda antes de tentar novamente.",
                    "dados": {"eventos_criados": criados}
                }

            try:
                criado = resposta["dados"]["evento"]
                story_points = evento.get("story_points")
                criado["story_points"] = story_points if isinstance(story_points, int) else 0
                criados.append(criado)
            except (KeyError, TypeError):
                return {
                    "status": "parcial",
                    "acao": "planejar",
                    "mensagem": "O Criar confirmou sucesso, mas não devolveu os dados do evento. Verifique sua agenda.",
                    "dados": {"eventos_criados": criados}
                }

            # O Criar sinaliza se o Google devolveu um horário diferente do pedido.
            conferencia = (resposta.get("fluxo") or {}).get("fim", {}).get("detalhe") or {}
            if conferencia.get("periodo_confere") is False:
                return {
                    "status": "parcial", "acao": "planejar",
                    "mensagem": "O Google devolveu um horário diferente do solicitado. Verifique sua agenda.",
                    "dados": {"eventos_criados": criados}
                }

        return {
            "status": "sucesso", "acao": "planejar",
            "mensagem": f"{len(criados)} tarefas criadas no Google Calendar!",
            "dados": {"eventos_criados": criados}
        }

    def verificar_disponibilidade(self, evento: dict, dias_autorizados: list[dict] | None = None) -> bool:
        """Só permite horários acordado que estejam inteiramente livres na agenda."""
        try:
            inicio = datetime.fromisoformat(evento["inicio"])
            fim = datetime.fromisoformat(evento["fim"])
            if inicio >= fim or not _horario_acordado(inicio, fim):
                return False
            # O Visualizar filtra janelas menores que DURACAO_MINIMA_LIVRE.
            # Para uma parte curta, confira os ocupados do intervalo exato,
            # sem alterar a configuração de visualização nem forçar um gap.
            if dias_autorizados or fim - inicio < config.DURACAO_MINIMA_LIVRE:
                resposta = self.visualizador.executar_json(
                    {"inicio": evento["inicio"], "fim": evento["fim"]},
                    incluir_ocupados=True,
                )
                if resposta.get("status") != "sucesso":
                    return False
                ocupados = resposta["dados"]["ocupados"]
                if not isinstance(ocupados, list):
                    return False
                for bloco in ocupados:

                    if not bloco_bloqueia(
                        bloco["tipo"],
                        bloco.get("transparencia")
                    ):
                        continue

                    a = datetime.fromisoformat(bloco["inicio"])
                    b = datetime.fromisoformat(bloco["fim"])

                    if a < fim and b > inicio:

                        if bloco["tipo"] == "dia_inteiro":

                            autorizado = any(
                                bloco["id"] == permitido["id"]
                                and max(a, inicio) >= datetime.fromisoformat(
                                    permitido["inicio"]
                                )
                                and min(b, fim) <= datetime.fromisoformat(
                                    permitido["fim"]
                                )
                                for permitido in (dias_autorizados or [])
                            )

                            if autorizado:
                                continue

                        return False

                return True
            resposta = self.visualizador.executar_json({
                "inicio": evento["inicio"], "fim": evento["fim"],
                # Aqui qualquer lacuna conta: um evento de 15 min também cabe.
                "duracao_minima_minutos": 0,
            })
            if resposta.get("status") != "sucesso":
                return False
            for bloco in resposta["dados"]["livres"]:
                livre_inicio = datetime.fromisoformat(bloco["inicio"])
                livre_fim = datetime.fromisoformat(bloco["fim"])
                if livre_inicio <= inicio and livre_fim >= fim:
                    return True
        except Exception:
            # Não permita agendar sem uma consulta de disponibilidade válida.
            return False
        return False

    def sobreposicoes(self, inicio: str, fim: str, ignorar_id: str | None = None) -> list[dict] | None:
        """Eventos da agenda e horários fixos que se sobrepõem ao intervalo (None se a agenda não respondeu).

        Horários fixos vêm com "fixo": True (não estão no Google Agenda).

        ``ignorar_id``: o próprio evento, na edição. Eventos de dia inteiro só
        contam quando ``DIA_INTEIRO_BLOQUEIA`` está ligado (o pedido de permissão
        para dias ocupados o dia inteiro é feito à parte, por ``_dias_inteiros_no_periodo``).
        """
        try:
            resposta = self.visualizador.executar_json({"inicio": inicio, "fim": fim}, incluir_ocupados=True)
            if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
                return None
            # Com incluir_ocupados, o Visualizar sempre manda a lista (vazia se nada ocupa).
            ocupados = resposta["dados"].get("ocupados", [])
            if not isinstance(ocupados, list):
                return None
            a, b = datetime.fromisoformat(inicio), datetime.fromisoformat(fim)
            encontrados = []
            for bloco in ocupados:
                if not isinstance(bloco, dict) or (ignorar_id and bloco.get("id") == ignorar_id):
                    continue
                if bloco.get("tipo") == "dia_inteiro" and not config.DIA_INTEIRO_BLOQUEIA:
                    continue
                if datetime.fromisoformat(bloco["inicio"]) < b and datetime.fromisoformat(bloco["fim"]) > a:
                    encontrados.append({campo: bloco.get(campo) for campo in ("titulo", "inicio", "fim")})
            # Horários fixos do perfil (aula, trabalho...), que não estão no Google Agenda.
            return encontrados + horarios_fixos.sobrepostos(a, b)
        except Exception:
            # Sem uma consulta válida, não dá para dizer que o horário está livre.
            return None

    def confirmar_evento(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Cria (ou descarta) o evento avulso que está aguardando confirmação.

        ``valores`` ({"inicio", "fim"}): o dia e o horário corrigidos no cartão
        de confirmação. Se não servirem (passado, sono, ocupado), o cartão volta
        com o motivo e a pendência continua.
        """
        evento = self.evento_pendente
        if evento is None:
            return {"status": "erro", "acao": "criar", "mensagem": "Não existe evento aguardando confirmação."}

        if confirmado and valores:
            corrigido, motivo = self._evento_corrigido(evento, valores)
            if motivo:
                return self._pedir_criacao(evento, aviso=motivo, sobreposicoes=self.sobreposicoes_mostradas)
            if (corrigido["inicio"], corrigido["fim"]) != (evento["inicio"], evento["fim"]):
                # Novo horário: as sobreposições avisadas antes não valem mais para ele.
                self.evento_pendente = evento = corrigido
                self.sobreposicoes_mostradas = []

        if confirmado:
            # Sobreposição que a pessoa ainda não viu (horário corrigido, ou um
            # evento criado depois da prévia): o cartão volta com o aviso.
            conflitos = self.sobreposicoes(evento["inicio"], evento["fim"])
            if conflitos is None:
                self.evento_pendente = None
                return {"status": "erro", "acao": "criar",
                        "mensagem": "Não consegui consultar sua agenda para esse horário. Nenhum evento foi criado."}
            if any(conflito not in self.sobreposicoes_mostradas for conflito in conflitos):
                self.sobreposicoes_mostradas = conflitos
                return self._pedir_criacao(evento, sobreposicoes=conflitos)

        # Apaga a pendência antes de criar: um segundo "sim" não repete o evento.
        self.evento_pendente = None
        self.sobreposicoes_mostradas = []
        self.dias_inteiros_do_evento = []
        if not confirmado:
            return {"status": "cancelado", "acao": "criar", "mensagem": "Agendamento cancelado. Nenhum evento foi criado."}

        self.cronograma_pendente = None
        try:
            # O início pode ter passado desde que a prévia foi mostrada.
            PedidoCriacao.model_validate(evento)
        except ValidationError:
            return {"status": "erro", "acao": "criar", "mensagem": "O evento já não está em uma data futura. Nenhum evento foi criado."}
        inicio, fim = datetime.fromisoformat(evento["inicio"]), datetime.fromisoformat(evento["fim"])
        if not _horario_acordado(inicio, fim):
            return {"status": "erro", "acao": "criar", "mensagem": "Esse horário cai no seu sono. Nenhum evento foi criado."}
        try:
            resposta = self.criador.executar_json(evento)
        except Exception as erro:
            return {"status": "erro", "acao": "criar", "mensagem": f"Falha ao criar evento: {erro}"}
        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return {"status": "erro", "acao": "criar", "mensagem": f"Não foi possível criar o evento: {mensagem}"}
        try:
            criado = resposta["dados"]["evento"]
            return {"status": "sucesso", "acao": "criar", "mensagem": f"Evento '{criado['titulo']}' criado com sucesso!", "dados": criado}
        except (KeyError, TypeError):
            return {"status": "erro", "acao": "criar", "mensagem": "O Google confirmou a criação, mas não devolveu os dados. Confira sua agenda antes de tentar novamente."}

    def _evento_corrigido(self, evento: dict, valores: dict) -> tuple[dict, str | None]:
        """O evento com o dia e o horário do cartão, ou o motivo de não servir."""
        try:
            inicio, fim = _horarios_do_cartao(valores)
            corrigido = PedidoCriacao.model_validate(
                {**evento, "inicio": inicio.isoformat(), "fim": fim.isoformat()}
            ).model_dump(mode="json", exclude_none=True)
        except ValidationError as erro:
            return evento, erro.errors()[0].get("msg", "Dados inválidos.").removeprefix("Value error, ")
        except ValueError as erro:
            return evento, str(erro)
        inicio = datetime.fromisoformat(corrigido["inicio"])
        fim = datetime.fromisoformat(corrigido["fim"])
        if not _horario_acordado(inicio, fim):
            return evento, (f"Esse horário cai no seu sono ({config.HORARIO_DORMIR:%H:%M} às "
                            f"{config.HORARIO_ACORDAR:%H:%M}).")
        # Sobreposição não impede: confirmar_evento avisa e a pessoa decide.
        return corrigido, None

    @staticmethod
    def _pedir_criacao(evento: dict, aviso: str | None = None, sobreposicoes: list[dict] | None = None) -> dict:
        """Prévia da criação: texto com "sim"/"não" (CLI) e o cartão editável (chat).

        ``sobreposicoes``: eventos que já ocupam parte do horário; não impedem,
        a pessoa decide se agenda mesmo assim.
        """
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        mensagem = (f"Confirma a criação de '{evento['titulo']}' "
                    f"no dia {inicio:%d/%m/%Y}, das {inicio:%H:%M} às {fim:%H:%M}? "
                    "Responda 'sim' ou 'não'.")
        if aviso:
            mensagem = f"{aviso} Escolha outro dia ou horário. {mensagem}"
        if sobreposicoes:
            mensagem = f"{_texto_sobreposicoes(sobreposicoes)} {mensagem}"
        return {"status": "confirmacao", "acao": "criar", "mensagem": mensagem,
                "formulario": {"acao": "criar", "titulo": evento["titulo"],
                               "inicio": evento["inicio"], "fim": evento["fim"], "aviso": aviso,
                               "sobreposicoes": sobreposicoes or []}}

    def _consultar(self, tipo: str, entrada: dict) -> dict:
        """Consulta a agenda no período (livres, eventos ou conflitos) e formata a resposta."""
        try:
            if tipo == "eventos":
                resposta = self.visualizador.executar_json(entrada, incluir_ocupados=True)
            elif tipo == "conflitos":
                resposta = self.visualizador.executar_json(
                    entrada, incluir_ocupados=True, incluir_conflitos=True
                )
            else:
                resposta = self.visualizador.executar_json(entrada)
        except Exception as erro:
            return {"status": "erro", "acao": "visualizar", "mensagem": f"Falha ao consultar a agenda: {erro}"}
        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return {"status": "erro", "acao": "visualizar", "mensagem": f"Não foi possível consultar a agenda: {mensagem}"}
        try:
            if tipo == "eventos":
                mensagem, eventos = _formatar_eventos(resposta)
                return {"status": "sucesso", "acao": "visualizar",
                        "mensagem": mensagem, "dados": {"eventos": eventos}}
            if tipo == "conflitos":
                mensagem, conflitos = _formatar_conflitos(resposta)
                return {"status": "sucesso", "acao": "visualizar",
                        "mensagem": mensagem, "dados": {"conflitos": conflitos}}
            return {"status": "sucesso", "acao": "visualizar",
                    "mensagem": _formatar_horarios(resposta), "dados": resposta["dados"]}
        except (KeyError, TypeError, ValueError) as erro:
            return {"status": "erro", "acao": "visualizar", "mensagem": f"Resposta inesperada: {erro}"}

    @staticmethod
    def _pedir_consulta(consulta: dict, aviso: str | None = None) -> dict:
        """Cartão da consulta: o período entendido, editável, antes de consultar."""
        inicio = datetime.fromisoformat(consulta["inicio"])
        fim = datetime.fromisoformat(consulta["fim"])
        mensagem = (f"Confirma a consulta de {consulta['inicio'][:10]} {inicio:%H:%M} "
                    f"a {consulta['fim'][:10]} {fim:%H:%M}? Responda 'sim' ou 'não'.")
        if aviso:
            mensagem = f"{aviso} {mensagem}"
        return {"status": "confirmacao", "acao": "visualizar", "mensagem": mensagem,
                "formulario": {"acao": "visualizar", "tipo": consulta["tipo"],
                               "inicio": consulta["inicio"], "fim": consulta["fim"], "aviso": aviso}}

    def confirmar_consulta(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Consulta a agenda no período do cartão (ou desiste da consulta)."""
        consulta = self.consulta_pendente
        if consulta is None:
            return {"status": "erro", "acao": "visualizar", "mensagem": "Não existe consulta aguardando confirmação."}
        if not confirmado:
            self.consulta_pendente = None
            return {"status": "cancelado", "acao": "visualizar", "mensagem": "Consulta cancelada."}
        entrada = {"inicio": consulta["inicio"], "fim": consulta["fim"]}
        if valores:
            try:
                inicio, fim = _horarios_do_cartao(valores)
                entrada = PedidoVisualizacao.model_validate(
                    {"inicio": inicio.isoformat(), "fim": fim.isoformat()}
                ).model_dump(mode="json", exclude_none=True)
            except ValidationError as erro:
                aviso = erro.errors()[0].get("msg", "Período inválido.").removeprefix("Value error, ")
                return self._pedir_consulta(consulta, aviso=aviso)
            except ValueError as erro:
                return self._pedir_consulta(consulta, aviso=str(erro))
        self.consulta_pendente = None
        return self._consultar(consulta["tipo"], entrada)

    def _localizar_evento(self, dados: dict, acao: str) -> tuple[dict | None, dict | None]:
        """Localiza um evento pelo título e dia antes de propor uma alteração."""
        titulo = dados.get("titulo_evento")
        dia_texto = dados.get("data_evento")
        if not isinstance(titulo, str) or not titulo.strip():
            return None, {"status": "esclarecimento", "acao": "esclarecer",
                          "mensagem": "Informe o título do evento que deseja alterar ou excluir."}
        try:
            dia = date.fromisoformat(dia_texto)
            if dia.isoformat() != dia_texto:
                raise ValueError()
        except (ValueError, TypeError):
            return None, {"status": "esclarecimento", "acao": "esclarecer",
                          "mensagem": "Informe a data do evento que deseja alterar ou excluir."}

        try:
            resposta = self.visualizador.executar_json(
                {
                    "inicio": datetime.combine(dia, time.min, tzinfo=config.FUSO).isoformat(),
                    "fim": datetime.combine(dia + timedelta(days=1), time.min, tzinfo=config.FUSO).isoformat(),
                },
                incluir_ocupados=True,
            )
        except Exception as erro:
            return None, {"status": "erro", "acao": "visualizar",
                          "mensagem": f"Falha ao localizar o evento na agenda: {erro}"}

        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return None, {"status": "erro", "acao": "visualizar",
                          "mensagem": f"Não foi possível consultar os eventos: {mensagem}"}

        dados_resposta = resposta.get("dados")
        ocupados = dados_resposta.get("ocupados") if isinstance(dados_resposta, dict) else None
        if not isinstance(ocupados, list):
            return None, {"status": "erro", "acao": "visualizar",
                          "mensagem": "A agenda não devolveu uma lista válida de eventos."}

        eventos = [
            evento for evento in ocupados
            if isinstance(evento, dict)
            and evento.get("tipo") in ("evento", "dia_inteiro")
            and str(evento.get("inicio", ""))[:10] == dia.isoformat()
        ]
        titulo_normalizado = _normalizar(titulo.strip())
        candidatos = [
            evento for evento in eventos
            if isinstance(evento.get("titulo"), str)
            and _normalizar(evento["titulo"].strip()) == titulo_normalizado
        ]
        hora = dados.get("hora_evento")
        if hora is not None:
            if not isinstance(hora, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hora):
                return None, {"status": "esclarecimento", "acao": "esclarecer",
                              "mensagem": "Informe o horário de início do evento no formato HH:MM."}
            candidatos = [
                evento for evento in candidatos
                if str(evento.get("inicio", ""))[11:16] == hora
            ]

        if len(candidatos) == 1:
            evento = candidatos[0]
            return {
                "id": evento.get("id"),
                "titulo": evento.get("titulo"),
                "inicio": evento.get("inicio"),
                "fim": evento.get("fim"),
            }, None

        if candidatos:
            horarios_inicio = {
                str(evento.get("inicio", ""))[11:16]
                for evento in candidatos
            }
            if (
                acao in ("editar", "excluir")
                and len(horarios_inicio) == 1
                and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", next(iter(horarios_inicio)))
            ):
                return None, {
                    "status": "indisponivel",
                    "acao": acao,
                    "encerrar_conversa": True,
                    "mensagem": (
                        f"O agente não é capaz de {acao} mais de um evento com o mesmo título "
                        "e horário de início. Faça essa operação pelo painel."
                    ),
                }
            opcoes = ", ".join(
                f"{evento.get('titulo')} às {str(evento.get('inicio', ''))[11:16]}"
                for evento in candidatos
            )
            mensagem = f"Encontrei mais de um evento com esse título nessa data ({opcoes}). Informe o horário de início."
        else:
            disponiveis = ", ".join(
                f"{evento.get('titulo')} às {str(evento.get('inicio', ''))[11:16]}"
                for evento in eventos
            )
            complemento = f" Eventos nessa data: {disponiveis}." if disponiveis else " Não há eventos nessa data."
            mensagem = f"Não encontrei '{titulo.strip()}' nessa data.{complemento} Confira o título e a data."
        return None, {"status": "esclarecimento", "acao": "esclarecer", "mensagem": mensagem}

    def _preparar_operacao_evento(self, acao: str, dados: dict | None) -> dict:
        """Resolve o alvo e deixa edição/exclusão aguardando confirmação."""
        dados_esperados = {"titulo_evento", "data_evento"}
        dados_opcionais = {"hora_evento"}
        if acao == "editar":
            dados_esperados.add("alteracoes")
        if acao == "editar" and isinstance(dados, dict):
            if not dados_esperados.issubset(dados) or set(dados) - dados_esperados - dados_opcionais:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Informe o título e a data do evento, além dos campos que deseja alterar."}
            alteracoes = dados.get("alteracoes")
            campos_validos = {"titulo", "inicio", "fim", "descricao", "local"}
            if not isinstance(alteracoes, dict) or not alteracoes or set(alteracoes) - campos_validos:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Diga quais informações do evento deseja alterar."}
            try:
                pedido_edicao = PedidoEdicao.model_validate({"id": "alvo", **alteracoes})
                alteracoes = pedido_edicao.model_dump(mode="json", exclude={"id"}, exclude_none=True)
            except ValidationError as erro:
                detalhe = erro.errors(include_url=False, include_context=False)[0].get("msg", "Dados inválidos.")
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": detalhe.removeprefix("Value error, ")}
            if not alteracoes:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Diga quais informações do evento deseja alterar."}
        elif acao == "excluir" and isinstance(dados, dict):
            if not dados_esperados.issubset(dados) or set(dados) - dados_esperados - dados_opcionais:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Informe o título e a data do evento que deseja excluir."}
            alteracoes = None
        else:
            return {"status": "esclarecimento", "acao": "esclarecer",
                    "mensagem": "Informe os dados do evento e as alterações desejadas."}

        if self.confirmar_visualizacao:
            # Chat web: antes de procurar, confirma qual evento (título, dia e hora).
            self.busca_pendente = {"acao": acao, "dados": dict(dados), "alteracoes": alteracoes}
            return self._pedir_busca(self.busca_pendente)
        return self._propor_operacao(acao, dados, alteracoes)

    @staticmethod
    def _pedir_busca(busca: dict, aviso: str | None = None) -> dict:
        """Cartão da busca: o evento que vai ser procurado, com dia e hora editáveis."""
        dados = busca["dados"]
        hora = dados.get("hora_evento")
        mensagem = (f"Vou procurar o evento '{dados['titulo_evento']}' no dia {dados['data_evento']}"
                    + (f" às {hora}" if hora else "") + ". Responda 'sim' ou 'não'.")
        if aviso:
            mensagem = f"{aviso} {mensagem}"
        return {"status": "confirmacao", "acao": busca["acao"], "mensagem": mensagem,
                "formulario": {"acao": "buscar", "operacao": busca["acao"], "titulo": dados["titulo_evento"],
                               "data": dados["data_evento"], "hora": hora, "aviso": aviso}}

    def confirmar_busca(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Procura o evento do cartão (com o dia e a hora corrigidos) e propõe a edição/exclusão.

        ``valores``: {"data": "2026-12-03", "hora": "10:45" ou vazio (o dia todo)}.
        """
        busca = self.busca_pendente
        if busca is None:
            return {"status": "erro", "acao": "editar", "mensagem": "Não existe busca aguardando confirmação."}
        if not confirmado:
            self.busca_pendente = None
            return {"status": "cancelado", "acao": busca["acao"],
                    "mensagem": "Busca cancelada. Nenhuma alteração foi feita."}
        dados = dict(busca["dados"])
        if valores:
            data_texto = str(valores.get("data") or "")
            hora = str(valores.get("hora") or "")
            try:
                if date.fromisoformat(data_texto).isoformat() != data_texto:
                    raise ValueError
            except ValueError:
                return self._pedir_busca(busca, aviso="Escolha um dia válido.")
            if hora and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", hora):
                return self._pedir_busca(busca, aviso="Escolha uma hora válida ou deixe em branco.")
            dados["data_evento"] = data_texto
            if hora:
                dados["hora_evento"] = hora
            else:
                dados.pop("hora_evento", None)
        self.busca_pendente = None
        return self._propor_operacao(busca["acao"], dados, busca["alteracoes"])

    def _propor_operacao(self, acao: str, dados: dict, alteracoes: dict | None) -> dict:
        """Localiza o evento e deixa a edição/exclusão aguardando confirmação."""
        evento, erro = self._localizar_evento(dados, acao)
        if erro:
            return {**erro, "pedido": acao}
        if not evento or not isinstance(evento.get("id"), str) or not evento["id"]:
            return {"status": "erro", "acao": acao,
                    "mensagem": "O evento localizado não tem um ID válido. Nenhuma alteração foi feita."}

        entrada = {"id": evento["id"], **(alteracoes or {})}
        self.operacao_pendente = {"acao": acao, "entrada": entrada, "evento": evento, "sobreposicoes": []}
        if "inicio" in entrada:
            conflitos = self.sobreposicoes(entrada["inicio"], entrada["fim"], ignorar_id=evento["id"])
            self.operacao_pendente["sobreposicoes"] = conflitos or []
        dias_inteiros: list[dict] = []
        if acao == "editar" and ({"inicio", "fim"} & set(alteracoes or {})):
            # O novo horário cai num dia marcado como ocupado o dia inteiro? Pede permissão.
            try:
                novo_inicio = datetime.fromisoformat(entrada.get("inicio") or evento["inicio"])
                novo_fim = datetime.fromisoformat(entrada.get("fim") or evento["fim"])
            except (TypeError, ValueError):
                novo_inicio = novo_fim = None
            if novo_inicio and novo_fim and novo_inicio < novo_fim:
                dias_inteiros = self._dias_inteiros_no_periodo(novo_inicio, novo_fim, ignorar_id=evento["id"])
            self.operacao_pendente["dias_inteiros"] = dias_inteiros
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        quando = f"{inicio:%d/%m/%Y}, às {inicio:%H:%M}"
        if fim.date() == inicio.date():
            quando += f"-{fim:%H:%M}"
        if acao == "excluir":
            mensagem = f"Confirma a exclusão de '{evento['titulo']}' em {quando}? Responda 'sim' ou 'não'."
        else:
            descricao = []
            rotulos = {"titulo": "título", "inicio": "início", "fim": "fim", "descricao": "descrição", "local": "local"}
            for campo, valor in alteracoes.items():
                exibido = valor
                if campo in ("inicio", "fim"):
                    momento = datetime.fromisoformat(valor)
                    exibido = momento.strftime("%d/%m/%Y às %H:%M")
                descricao.append(f"{rotulos[campo]}: {exibido or '(vazio)'}")
            mensagem = (
                f"Confirma a edição de '{evento['titulo']}' em {quando}? "
                f"Alterações: {'; '.join(descricao)}. Responda 'sim' ou 'não'."
            )
            if self.operacao_pendente["sobreposicoes"]:
                mensagem = f"{_texto_sobreposicoes(self.operacao_pendente['sobreposicoes'])} {mensagem}"
            if dias_inteiros:
                resumo = _resumo_dos_dias(dias_inteiros)
                mensagem = (
                    f"{_aviso_dia_inteiro(resumo)}\n\n"
                    f"Quer mover '{evento['titulo']}' para esse horário **mesmo assim**? "
                    f"Alterações: {'; '.join(descricao)}. Responda 'sim' ou 'não'."
                )
                return {"status": "confirmacao", "acao": acao, "mensagem": mensagem,
                        "permissao_dia_inteiro": True, "dias_ocupados": resumo}
        return {"status": "confirmacao", "acao": acao, "mensagem": mensagem,
                "formulario": _cartao_da_operacao(self.operacao_pendente)}

    def _confirmar_operacao_evento(self, confirmado: bool, valores: dict | None = None) -> dict:
        """Edita ou exclui o evento pendente.

        ``valores`` ({"inicio", "fim"}), só na edição: o novo dia e horário
        corrigidos no cartão. Se não servirem, o cartão volta com o motivo.
        """
        operacao = self.operacao_pendente
        if confirmado and valores and operacao and operacao["acao"] == "editar":
            try:
                inicio, fim = _horarios_do_cartao(valores)
                if inicio <= datetime.now(config.FUSO):
                    raise ValueError("Esse horário já passou.")
                if not _horario_acordado(inicio, fim):
                    raise ValueError(f"Esse horário cai no seu sono ({config.HORARIO_DORMIR:%H:%M} às "
                                     f"{config.HORARIO_ACORDAR:%H:%M}).")
                entrada = PedidoEdicao.model_validate(
                    {**operacao["entrada"], "inicio": inicio.isoformat(), "fim": fim.isoformat()}
                ).model_dump(mode="json", exclude_none=True)
            except ValidationError as erro:
                aviso = erro.errors()[0].get("msg", "Dados inválidos.").removeprefix("Value error, ")
                return self._repetir_operacao(operacao, aviso)
            except ValueError as erro:
                return self._repetir_operacao(operacao, str(erro))
            if (entrada["inicio"], entrada["fim"]) != (operacao["entrada"].get("inicio"), operacao["entrada"].get("fim")):
                # Novo horário: avisa as sobreposições dele antes de salvar.
                conflitos = self.sobreposicoes(entrada["inicio"], entrada["fim"], ignorar_id=entrada["id"])
                operacao = {**operacao, "entrada": entrada, "sobreposicoes": conflitos or []}
                self.operacao_pendente = operacao
                if conflitos:
                    return {"status": "confirmacao", "acao": "editar",
                            "mensagem": _texto_sobreposicoes(conflitos),
                            "formulario": _cartao_da_operacao(operacao)}
            operacao = {**operacao, "entrada": entrada}
        self.operacao_pendente = None
        if not confirmado:
            return {"status": "cancelado", "acao": operacao["acao"],
                    "mensagem": "Operação cancelada. Nenhuma alteração foi feita."}

        acao = operacao["acao"]
        agente = self.editor if acao == "editar" else self.excluidor
        try:
            resposta = agente.executar_json(operacao["entrada"])
        except Exception as erro:
            return {"status": "erro", "acao": acao, "mensagem": f"Falha ao {acao} o evento: {erro}"}
        if not isinstance(resposta, dict) or resposta.get("status") != "sucesso":
            detalhe = resposta.get("erro") if isinstance(resposta, dict) else None
            mensagem = detalhe.get("mensagem") if isinstance(detalhe, dict) else "Falha desconhecida."
            return {"status": "erro", "acao": acao, "mensagem": f"Não foi possível {acao} o evento: {mensagem}"}

        if acao == "editar":
            evento = (resposta.get("dados") or {}).get("evento")
            if not isinstance(evento, dict):
                return {"status": "erro", "acao": acao,
                        "mensagem": "A edição foi confirmada, mas os dados do evento não foram devolvidos. Confira sua agenda."}
            return {"status": "sucesso", "acao": acao,
                    "mensagem": f"Evento '{evento.get('titulo', 'sem título')}' atualizado com sucesso!",
                    "dados": {"evento": evento}}

        evento = operacao["evento"]
        return {"status": "sucesso", "acao": acao,
                "mensagem": f"Evento '{evento['titulo']}' excluído com sucesso.",
                "dados": {"evento_id": evento["id"], "titulo": evento["titulo"], "evento": evento}}

    @staticmethod
    def _repetir_operacao(operacao: dict, aviso: str) -> dict:
        """A edição corrigida não serve: o cartão volta com o motivo."""
        return {"status": "confirmacao", "acao": operacao["acao"],
                "mensagem": f"{aviso} Escolha outro dia ou horário.",
                "formulario": {**_cartao_da_operacao(operacao), "aviso": aviso}}

    def executar(self, pedido: str) -> dict:
        """Responde um pedido em texto livre.

        Em falha ("erro"/"esclarecimento") de um pedido entendido, a resposta
        leva "pedido" (visualizar, criar, editar ou excluir): quem mostra a
        mensagem pode orientar a mandar um novo pedido completo daquele tipo.
        """
        self._pedido_atual = None
        resposta = self._executar(pedido)
        if (resposta.get("status") in ("erro", "esclarecimento") and "pedido" not in resposta
                and self._pedido_atual in ("visualizar", "criar", "editar", "excluir")):
            resposta = {**resposta, "pedido": self._pedido_atual}
        return resposta

    def _executar(self, pedido: str) -> dict:
        """Interpreta cada pedido de forma independente, sem memória de esclarecimentos."""
        if not isinstance(pedido, str) or not pedido.strip():
            return {"status": "erro", "acao": "esclarecer", "mensagem": "Descreva o que deseja fazer."}
        pedido = pedido.strip()

        if self.busca_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": self.busca_pendente["acao"],
                        "mensagem": "Responda 'sim' para procurar o evento ou 'não' para cancelar."}
            return self.confirmar_busca(confirmacao)

        if self.consulta_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": "visualizar",
                        "mensagem": "Responda 'sim' para consultar ou 'não' para cancelar."}
            return self.confirmar_consulta(confirmacao)

        if self.operacao_pendente is not None:
            resposta = _normalizar(pedido)
            if resposta in ("nao", "cancelar"):
                return self._confirmar_operacao_evento(False)
            if resposta == "sim":
                return self._confirmar_operacao_evento(True)
            return {"status": "confirmacao", "acao": self.operacao_pendente["acao"],
                    "mensagem": "Responda 'sim' para confirmar ou 'não' para cancelar a operação."}

        # A única mensagem contextual é 'sim'/'não' para um evento já confirmado na prévia.
        # No chat web a resposta vem dos botões (POST /chat/confirmar); o texto
        # continua valendo para quem usa o Supervisor fora do navegador.
        if self.evento_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": "criar",
                        "mensagem": "Responda 'sim' para criar o evento ou 'não' para cancelar."}
            return self.confirmar_evento(confirmacao)

        # Prévia de um cronograma aguardando: "sim"/"não" é lido pela string, sem LLM.
        if self.cronograma_pendente is not None:
            confirmacao = classificar_confirmacao(pedido)
            if confirmacao is None:
                return {"status": "confirmacao", "acao": "planejar",
                        "mensagem": "Responda 'sim' para criar os eventos ou 'não' para cancelar."}
            return self.confirmar_agendamento(confirmacao)

        # Antes da LLM: ela poderia transformar "-1h" em um horário válido.
        if tem_numero_negativo(pedido):
            return {"status": "esclarecimento", "acao": "esclarecer",
                    "mensagem": "Horários, durações e prazos não podem ser negativos. Envie um novo pedido completo."}

        # Pedido de projeto não depende da LLM (e pode citar "agenda" ou "marcar").
        # O Supervisor não planeja: devolve status "indisponivel" com acao
        # "planejar", e quem chamou encaminha o texto ao Planejador
        # (backend/chat.py emite "pedir_projeto"; cli.py chama o fluxo de projeto).
        if pede_projeto(pedido):
            return self._indisponivel("planejar")

        agora_dt = datetime.now(config.FUSO)
        try:
            prompt = PROMPT_SUPERVISOR.format(
                agora=_calendario_para_o_prompt(agora_dt), pedido=pedido
            )
            texto_llm = self.consultar_llm(prompt)
            interpretacao = InterpretacaoSupervisor.model_validate(extrair_json(texto_llm))
        except (ErroLLM, ValueError, ValidationError, TypeError) as erro:
            return {"status": "erro", "acao": "interpretar", "mensagem": f"Não consegui interpretar o pedido: {erro}"}
        self._pedido_atual = interpretacao.acao

        # Consulta de um dia citado no texto não precisa de horário: se a LLM
        # pediu mais dados, consulta o dia inteiro.
        if interpretacao.acao == "esclarecer" and consulta_agenda(pedido):
            dia_inteiro = _consulta_do_dia(pedido, agora_dt)
            if dia_inteiro:
                interpretacao = InterpretacaoSupervisor(acao="visualizar", dados=dia_inteiro)

        if interpretacao.acao == "esclarecer":
            mensagem = (interpretacao.pergunta or "Informações insuficientes.").strip()
            # A LLM às vezes já pede o novo pedido: não repetir.
            if "novo pedido" not in _normalizar(mensagem):
                mensagem += " Envie um novo pedido completo."
            return {"status": "esclarecimento", "acao": "esclarecer", "mensagem": mensagem}

        if interpretacao.acao == "visualizar":
            try:
                dados = interpretacao.dados
                campos_validos = {"inicio", "fim", "tipo"}
                if (
                    not isinstance(dados, dict)
                    or not {"inicio", "fim"}.issubset(dados)
                    or set(dados) - campos_validos
                ):
                    raise ValueError("Informe início e fim.")
                tipo = dados.get("tipo", "livres")
                if tipo not in ("livres", "eventos", "conflitos"):
                    raise ValueError("Escolha entre consultar horários livres, eventos marcados ou conflitos.")
                periodo = PedidoVisualizacao.model_validate(
                    {"inicio": dados["inicio"], "fim": dados["fim"]}
                )
                periodo = _ajustar_data_da_consulta(pedido, periodo, agora_dt)
            except (ValidationError, ValueError, TypeError):
                return {"status": "esclarecimento", "acao": "esclarecer", "mensagem": "Não consegui identificar um período válido para consulta."}
            entrada = periodo.model_dump(mode="json", exclude_none=True)
            if self.confirmar_visualizacao:
                self.consulta_pendente = {"tipo": tipo, **entrada}
                return self._pedir_consulta(self.consulta_pendente)
            return self._consultar(tipo, entrada)

        if interpretacao.acao == "criar":
            dados = interpretacao.dados
            if not isinstance(dados, dict) or set(dados) != {"titulo", "inicio", "fim"}:
                return {"status": "esclarecimento", "acao": "esclarecer",
                        "mensagem": "Faltou o título, o dia, o início ou o término do evento. Envie um novo pedido completo."}
            try:
                datetime.fromisoformat(dados["inicio"])
                datetime.fromisoformat(dados["fim"])
                evento = PedidoCriacao.model_validate(dados).model_dump(mode="json", exclude_none=True)
            except ValidationError as erro:
                detalhe = erro.errors()[0].get("msg", "Dados inválidos.")
                return {"status": "esclarecimento", "acao": "esclarecer", "mensagem": detalhe.removeprefix("Value error, ")}
            except (ValueError, TypeError, KeyError):
                return {"status": "esclarecimento", "acao": "esclarecer", "mensagem": "Não entendi o título, o dia ou os horários do evento. Envie um novo pedido completo."}

            inicio = datetime.fromisoformat(evento["inicio"])
            fim = datetime.fromisoformat(evento["fim"])
            if not _horario_acordado(inicio, fim):
                return {"status": "erro", "acao": "criar",
                        "mensagem": ("Não é possível criar eventos durante o sono "
                                     f"({config.HORARIO_DORMIR:%H:%M} às {config.HORARIO_ACORDAR:%H:%M}). Nenhum evento foi criado.")}
            conflitos = self.sobreposicoes(evento["inicio"], evento["fim"])
            if conflitos is None:
                return {"status": "erro", "acao": "criar",
                        "mensagem": "Não consegui consultar sua agenda para esse horário. Nenhum evento foi criado."}

            # Sobreposição não impede: o cartão avisa e a pessoa decide se agenda mesmo assim.
            self.evento_pendente = evento
            self.sobreposicoes_mostradas = conflitos
            self.dias_inteiros_do_evento = self._dias_inteiros_no_periodo(inicio, fim)
            if self.dias_inteiros_do_evento:
                # Dia ocupado o dia inteiro: pede permissão com os botões "Agendar mesmo assim"
                # e "Cancelar" (no lugar do cartão editável).
                resumo = _resumo_dos_dias(self.dias_inteiros_do_evento)
                mensagem = (
                    f"{_aviso_dia_inteiro(resumo)}\n\n"
                    f"Quer agendar **{evento['titulo']}** no dia {inicio:%d/%m/%Y}, "
                    f"das {inicio:%H:%M} às {fim:%H:%M}, **mesmo assim**? "
                    "Responda 'sim' ou 'não'."
                )
                if conflitos:
                    mensagem = f"{_texto_sobreposicoes(conflitos)} {mensagem}"
                return {"status": "confirmacao", "acao": "criar", "permissao_dia_inteiro": True,
                        "dias_ocupados": resumo, "mensagem": mensagem}
            return self._pedir_criacao(evento, sobreposicoes=conflitos)

        if interpretacao.acao in ("editar", "excluir"):
            return self._preparar_operacao_evento(interpretacao.acao, interpretacao.dados)

        return self._indisponivel(interpretacao.acao)

    @staticmethod
    def _indisponivel(acao: str) -> dict:
        mensagens = {
            "planejar": ("Isso é um pedido de projeto: quem cuida dele é o Planejador, que divide "
                         "o projeto em etapas e encaixa na sua agenda. Descreva o que o software "
                         "faz, as funcionalidades e, se tiver, o prazo."),
            "fora_escopo": ("Não entendi. Você quer visualizar sua agenda, criar, editar ou "
                            "excluir um evento, ou planejar um projeto? Pode me dizer que eu faço!"),
        }
        return {"status": "indisponivel", "acao": acao,
                "mensagem": mensagens.get(acao, "Essa funcionalidade ainda não está disponível.")}
