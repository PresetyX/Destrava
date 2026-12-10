"""Encaixe deterministico de tarefas Pomodoro nos horarios livres.

Regras:
- Ordem livre: uma etapa só começa depois que TODAS as suas dependências
  terminaram (core/dependencias.py). Em cada brecha, entre as etapas liberadas,
  vale a ordem original do plano, e entra a primeira que cabe inteira na brecha;
  se nenhuma cabe inteira, a primeira divisão válida é escolhida.
  Cada parte dividida tem ao menos metade do tempo de um story point do perfil.
  Sem dependências informadas, cada etapa depende da anterior (a fila de antes).
- Preservar pelo menos MINIMO_LIVRE_DIA de tempo livre APOS agendar cada tarefa.
- Sem limite de horas fixo de projeto, desde que a reserva diaria seja preservada.
- Nao cria nada no Google; apenas devolve a previa.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from destrava.core import config, horarios_fixos, pomodoro
from destrava.core.dependencias import dependencias_da_tarefa
from destrava.core.pomodoro import gerar_sessoes_pomodoro, minutos_de_trabalho


class SemEspacoPomodoro(ValueError):
    """Nao foi possivel encaixar todas as tarefas antes do prazo."""


def _no_fuso(valor: datetime) -> datetime:
    return (valor.replace(tzinfo=config.FUSO) if valor.tzinfo is None
            else valor.astimezone(config.FUSO))


def _proximo_minuto(valor: datetime) -> datetime:
    if valor.second or valor.microsecond:
        return valor.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return valor


def periodo_acordado(dia) -> tuple[datetime, datetime]:
    """Do acordar do `dia` até a hora de dormir (no dia seguinte, se for após a meia-noite)."""
    acordar = datetime.combine(dia, config.HORARIO_ACORDAR, tzinfo=config.FUSO)
    dormir = datetime.combine(dia, config.HORARIO_DORMIR, tzinfo=config.FUSO)
    if dormir <= acordar:
        dormir += timedelta(days=1)
    return acordar, dormir


def _janelas_acordadas(livres: list[dict], agora: datetime) -> list[list[datetime]]:
    """Clipa blocos a partir de agora e separa por dia, entre acordar e dormir.

    Os horários fixos do perfil (config.HORARIOS_FIXOS) são descontados: o
    planejamento nunca encaixa etapas neles.

    Depois do recorte, uma janela pode ficar menor que a "hora livre" da conta
    (config.DURACAO_MINIMA_LIVRE): ex.: livre das 14h às 15h, agora 14h40 e
    mínimo de 30 min. Essas sobras não contam como horário livre.
    """
    janelas = []
    for bloco in livres:
        inicio = _no_fuso(datetime.fromisoformat(bloco["inicio"]))
        fim = _no_fuso(datetime.fromisoformat(bloco["fim"]))
        if fim <= inicio:
            raise ValueError("Horario livre com fim anterior ao inicio.")
        inicio = max(inicio, agora)
        # Começa um dia antes: quem dorme depois da meia-noite (ex.: 01h) ainda
        # está no "dia" anterior até essa hora.
        dia = inicio.date() - timedelta(days=1)
        while dia <= fim.date():
            acordar, dormir = periodo_acordado(dia)
            a, b = max(inicio, acordar), min(fim, dormir)
            if b > a:
                janelas.append([a, b])
            dia += timedelta(days=1)
    # Unir intervalos eventualmente sobrepostos (evita contar a mesma hora duas vezes).
    unidas = []
    for a, b in sorted(janelas, key=lambda item: item[0]):
        if unidas and a <= unidas[-1][1]:
            unidas[-1][1] = max(unidas[-1][1], b)
        else:
            unidas.append([a, b])
    # Horários fixos (aula, trabalho...) não recebem etapas de projeto.
    unidas = horarios_fixos.descontar(unidas)
    minimo = config.DURACAO_MINIMA_LIVRE
    return [janela for janela in unidas if janela[1] - janela[0] >= minimo]


def _descricao_planejamento(
    tarefa: dict,
    minutos_trabalho: int,
    titulos_por_etapa: dict
) -> str:
    """Monta a descrição do evento com os dados do Planejador."""

    titulo = tarefa["titulo"].strip()
    etapa = tarefa.get("etapa")

    if isinstance(etapa, int) and not isinstance(etapa, bool) and etapa >= 0:
        linhas = [f"Etapa {etapa} — {titulo}"]
    else:
        linhas = [f"Tarefa: {titulo}"]

    campos = (
        ("objetivo", "Objetivo"),
        ("entregaveis", "Entregáveis"),
        ("demonstracao", "Demonstração"),
    )

    for chave, rotulo in campos:
        valor = tarefa.get(chave)
        if isinstance(valor, str) and valor.strip():
            linhas.append(f"{rotulo}: {valor.strip()}")

    dependencias = dependencias_da_tarefa(tarefa)

    if dependencias is None:
        linhas.append("Dependência: Não informada.")

    elif not dependencias:
        linhas.append("Dependência: Nenhuma.")

    else:
        nomes = [
            f"Etapa {etapa} — {titulos_por_etapa[etapa]}" if titulos_por_etapa.get(etapa)
            else f"Etapa {etapa} (título não encontrado)"
            for etapa in dependencias
        ]
        rotulo = "Dependência" if len(nomes) == 1 else "Dependências"
        linhas.append(f"{rotulo}: {'; '.join(nomes)}")

    linhas.append(f"Trabalho estimado: {minutos_trabalho} minutos.")
    return "\n".join(linhas)


def _descricao_pomodoro(sessoes: list[dict], minutos_trabalho: int) -> str:
    pausa = sum(s["duracao_minutos"] for s in sessoes if s["tipo"] != "foco")
    linhas = [
        "Destrava - Tecnica Pomodoro",
        f"Trabalho efetivo: {minutos_trabalho} minutos | Pausas: {pausa} minutos",
        "Ciclos:",
    ]
    nomes = {"foco": "Foco", "pausa_curta": "Pausa curta", "pausa_longa": "Pausa longa"}
    for sessao in sessoes:
        a = datetime.fromisoformat(sessao["inicio"])
        b = datetime.fromisoformat(sessao["fim"])
        linhas.append(f"{a:%H:%M}-{b:%H:%M} | {nomes[sessao['tipo']]}")
    return "\n".join(linhas)


def _maior_trabalho_que_cabe(
    inicio: datetime,
    limite: datetime,
    trabalho_restante: int,
    usar_pomodoro: bool,
) -> int:
    """Maior quantidade de foco que cabe até `limite`, incluindo as pausas.

    Reutiliza o Pomodoro original, sem alterar os ciclos. A busca binária
    encontra a quantidade máxima de foco, em minutos inteiros.
    """
    minutos_calendario = int((limite - inicio).total_seconds() // 60)
    if minutos_calendario <= 0:
        return 0
    if not usar_pomodoro:
        return min(trabalho_restante, minutos_calendario)

    menor, maior = 1, min(trabalho_restante, minutos_calendario)
    resposta = 0
    while menor <= maior:
        meio = (menor + maior) // 2
        sessoes = gerar_sessoes_pomodoro(inicio, meio)
        fim = datetime.fromisoformat(sessoes[-1]["fim"])
        if fim <= limite:
            resposta = meio
            menor = meio + 1
        else:
            maior = meio - 1
    return resposta


def _dependencias_por_indice(tarefas: list[dict]) -> list[set[int]]:
    """Para cada tarefa (pela posição), as posições das tarefas que ela espera.

    Sem dependência informada, espera a anterior (fila). Uma dependência de
    etapa que não está na lista (ex.: já concluída) não bloqueia nada.

    Raises:
        ValueError: dependência de uma etapa que vem depois (o encaixe travaria).
    """
    posicao_por_etapa = {
        tarefa["etapa"]: indice for indice, tarefa in enumerate(tarefas) if "etapa" in tarefa
    }
    resultado: list[set[int]] = []
    for indice, tarefa in enumerate(tarefas):
        etapas = dependencias_da_tarefa(tarefa)
        if etapas is None:
            resultado.append({indice - 1} if indice else set())
            continue
        posicoes = set()
        for etapa in etapas:
            posicao = posicao_por_etapa.get(etapa)
            if posicao is None:
                continue
            if posicao >= indice:
                raise ValueError(
                    f"A etapa {tarefa.get('etapa')} depende da etapa {etapa}, que não é anterior a ela."
                )
            posicoes.add(posicao)
        resultado.append(posicoes)
    return resultado


def encaixar_tarefas_pomodoro(
    tarefas: list[dict],
    livres: list[dict],
    *,
    agora: datetime | None = None,
    usar_pomodoro: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Distribui as etapas nas janelas livres, em ordem livre (regras no topo).

    Percorre as janelas em ordem cronológica. Em cada brecha, escolhe entre as
    etapas liberadas (todas as dependências terminadas): na ordem original, a
    primeira que cabe inteira; se nenhuma cabe, a primeira divisão válida.
    Cada divisão preserva o mínimo de meio story point de foco tanto na parte
    atual quanto no restante. Cada etapa pode virar vários eventos
    (até em dias diferentes). O Pomodoro é gerado novamente para cada parte, o
    tempo de pausa integra a duração ocupada no calendário, e 2h por dia
    permanecem disponíveis ao estudante. Os eventos saem em ordem cronológica.

    Sem efeitos colaterais: se uma etapa não couber até o prazo, lança
    SemEspacoPomodoro e não devolve um cronograma parcial ao Supervisor.
    """
    if not tarefas:
        raise ValueError("Nenhuma tarefa recebida.")
    if not isinstance(usar_pomodoro, bool):
        raise TypeError("usar_pomodoro deve ser True ou False.")

    agora = _no_fuso(agora or datetime.now(config.FUSO))
    janelas = _janelas_acordadas(livres, agora)

    tempo_livre_por_dia = defaultdict(timedelta)
    for a, b in janelas:
        tempo_livre_por_dia[a.date()] += b - a
    tempo_agendado_por_dia = defaultdict(timedelta)
    reserva = config.MINIMO_LIVRE_DIA
    janelas = [janela for janela in janelas if tempo_livre_por_dia[janela[0].date()] > reserva]

    titulos_por_etapa = {
        tarefa["etapa"]: tarefa["titulo"]
        for tarefa in tarefas
        if "etapa" in tarefa
    }
    espera = _dependencias_por_indice(tarefas)
    trabalho_total = [minutos_de_trabalho(tarefa) for tarefa in tarefas]
    # Ler o valor calibrado do perfil a cada encaixe, nunca fixá-lo na importação.
    # Arredondar para cima: os eventos trabalham com minutos inteiros.
    minimo_parte = (pomodoro.MINUTOS_POR_STORY_POINT + 1) // 2
    restante = list(trabalho_total)
    concluida = [total == 0 for total in trabalho_total]
    partes: list[list[dict]] = [[] for _ in tarefas]

    # As janelas estão em ordem cronológica e o tempo só avança: uma etapa
    # nunca começa antes de suas dependências terminarem.
    for janela in janelas:
        # Cada etapa usa uma janela no máximo uma vez: não reiniciamos o Pomodoro
        # no mesmo intervalo para eliminar pausas. Outra etapa liberada pode
        # usar a sobra da janela.
        usadas_na_janela: set[int] = set()
        while True:
            dia = janela[0].date()
            inicio = _proximo_minuto(max(janela[0], agora))
            saldo_utilizavel = (tempo_livre_por_dia[dia]
                                - tempo_agendado_por_dia[dia] - reserva)
            limite = min(janela[1], inicio + saldo_utilizavel)
            liberadas = [
                indice for indice in range(len(tarefas))
                if not concluida[indice] and indice not in usadas_na_janela
                and all(concluida[d] for d in espera[indice])
            ]
            if not liberadas or limite <= inicio:
                break

            escolhida, foco = None, 0
            for indice in liberadas:
                cabe = _maior_trabalho_que_cabe(inicio, limite, restante[indice], usar_pomodoro)
                if cabe == restante[indice]:
                    escolhida, foco = indice, cabe
                    break
            if escolhida is None:
                for indice in liberadas:
                    cabe = _maior_trabalho_que_cabe(inicio, limite, restante[indice], usar_pomodoro)
                    # Não deixe uma sobra menor que o mínimo: reduza esta parte
                    # para preservar pelo menos meio story point para depois.
                    parcial = min(cabe, restante[indice] - minimo_parte)
                    if parcial >= minimo_parte:
                        escolhida, foco = indice, parcial
                        break
            if foco <= 0:
                break

            if usar_pomodoro:
                sessoes = gerar_sessoes_pomodoro(inicio, foco)
                fim = datetime.fromisoformat(sessoes[-1]["fim"])
            else:
                sessoes = []
                fim = inicio + timedelta(minutes=foco)

            restante[escolhida] -= foco
            concluida[escolhida] = restante[escolhida] == 0
            usadas_na_janela.add(escolhida)
            partes[escolhida].append({
                "inicio": inicio, "fim": fim,
                "foco": foco, "restante": restante[escolhida],
                "sessoes": sessoes,
            })
            tempo_agendado_por_dia[dia] += fim - inicio
            janela[0] = fim

    faltando = [indice for indice in range(len(tarefas)) if not concluida[indice]]
    if faltando:
        modo = "com Pomodoro" if usar_pomodoro else "sem Pomodoro"
        raise SemEspacoPomodoro(
            f"Nao ha horario suficiente para '{tarefas[faltando[0]]['titulo']}' {modo}, "
            f"mantendo {int(reserva.total_seconds() / 60)} minutos "
            "livres por dia. Nenhum evento foi criado."
        )

    agendados: list[tuple[datetime, dict, dict | None]] = []
    for indice, tarefa in enumerate(tarefas):
        story_points = tarefa.get("story_points")
        if not isinstance(story_points, int):
            story_points = 0
        # Sabemos a quantidade de partes apenas depois de encaixar a etapa toda.
        qtd_partes = len(partes[indice])
        for numero, parte in enumerate(partes[indice], start=1):
            sufixo_parte = f" - Parte {numero}/{qtd_partes}" if qtd_partes > 1 else ""
            titulo = f"[Destrava] {tarefa['titulo']}{sufixo_parte}"
            if usar_pomodoro:
                titulo += " (Pomodoro)"
            descricao = _descricao_planejamento(tarefa, trabalho_total[indice], titulos_por_etapa)
            if qtd_partes > 1:
                descricao += (
                    f"\nParte {numero}/{qtd_partes}: {parte['foco']} minutos de trabalho nesta parte."
                    f"\nRestante da etapa após esta parte: {parte['restante']} minutos."
                )
            if usar_pomodoro:
                descricao += (
                    "\n\nTécnica Pomodoro: ciclos de até 25 minutos de foco com pausas.\n"
                    + _descricao_pomodoro(parte["sessoes"], parte["foco"])
                )
            else:
                descricao += (
                    "\n\nDestrava - Prazo corrido (sem tecnica Pomodoro)\n"
                    "Técnica Pomodoro: não utilizada. Sem pausas Pomodoro programadas."
                )
            evento = {
                "titulo": titulo,
                "inicio": parte["inicio"].isoformat(),
                "fim": parte["fim"].isoformat(),
                "descricao": descricao,
                "story_points": story_points,
            }
            detalhe = {"titulo": titulo, "sessoes": parte["sessoes"]} if usar_pomodoro else None
            agendados.append((parte["inicio"], evento, detalhe))

    agendados.sort(key=lambda item: item[0])
    eventos = [evento for _, evento, _ in agendados]
    detalhes = [detalhe for _, _, detalhe in agendados if detalhe is not None]
    return eventos, detalhes

def calcular_deficit_minimo(
    tarefas: list[dict],
    livres: list[dict],
    *,
    agora: datetime | None = None,
) -> int:
    """Retorna o deficit MINIMO, em minutos, sem pausas Pomodoro.

    Considera a soma de tempo utilizavel apos a reserva de cada dia.
    Se retornar zero e o encaixe falhar, o problema e a fragmentacao
    dos intervalos livres (o total por si so nao garante encaixe).
    """
    agora = _no_fuso(agora or datetime.now(config.FUSO))
    por_dia = defaultdict(timedelta)
    for inicio, fim in _janelas_acordadas(livres, agora):
        por_dia[inicio.date()] += fim - inicio

    minutos_disponiveis = sum(
        max(0, int((duracao - config.MINIMO_LIVRE_DIA).total_seconds() // 60))
        for duracao in por_dia.values()
    )
    minutos_necessarios = sum(minutos_de_trabalho(tarefa) for tarefa in tarefas)
    return max(0, minutos_necessarios - minutos_disponiveis)
