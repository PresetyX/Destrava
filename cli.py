"""CLI do Destrava: ferramentas da agenda, Planejador, projeto completo e Supervisor.

Visualizar e criar recebem um JSON e devolvem um JSON (sem LLM), no mesmo
formato: {"status", "acao", "periodo", "dados", "fluxo", "erro"}.

    1 visualizar  entrada: {"inicio": "...", "fim": "..."}
                  dados:   {"livres": [...], "total_minutos_livres": ...}
                  Se "fim" for igual a "inicio", o período vira o dia inteiro.

    2 criar       entrada: {"titulo": "...", "inicio": "...", "fim": "..."}
                  dados:   {"evento": {"id", "titulo", "inicio", "fim", "link"}}

Pedido inválido ou falha no Google: status "erro" e o campo "erro" preenchido.

As datas são ISO 8601 (ex.: "2026-11-04T14:00:00-03:00"); sem fuso, valem no
horário de config.FUSO. O formato completo está em docs/contrato.md.

    3 planejador  entrada: a descrição do projeto em texto livre e o prazo
                           (AAAA-MM-DD; Enter usa daqui a 14 dias)
                  saída:   {"tarefas": [{"etapa", "titulo", "objetivo",
                                         "entregaveis", "demonstracao",
                                         "dependencias", "story_points"}]}
                  Só o plano, em JSON, com os story points do LLM. Depois dá
                  para replanejar uma etapa: o número dela e o que não ficou bom.

    4 projeto     O mesmo fluxo do chat web: Planejador + story points da rede
                  neural + encaixe na agenda (Supervisor), com prévia e
                  confirmação antes de criar qualquer evento. O prazo é lido do
                  próprio texto ("até sexta", "tenho uma semana", "20/12"); se
                  não houver, é perguntado. Antes de agendar, dá para replanejar
                  uma etapa dizendo o que não ficou bom (como o botão Replanejar
                  do chat web).

    5 supervisor  Conversa em texto livre com o Supervisor: consultar horários,
                  criar, editar ou excluir eventos (sempre com confirmação). Um
                  pedido de projeto ("quero criar um app de gastos até sexta")
                  é encaminhado ao fluxo da opção 4.

As opções 3, 4 e 5 usam o LLM (Ollama) e podem levar alguns minutos. A 4 também
usa o modelo de story points: local (requirements-ia.txt) ou o servidor de IA
(STORY_POINTS_URL). Se ele não estiver disponível, a CLI avisa e segue com a
estimativa do LLM.

Uso (na raiz do projeto):
    python cli.py
    Opção: 1
    JSON: {"inicio": "2026-11-04T00:00:00-03:00", "fim": "2026-11-05T00:00:00-03:00"}

    python cli.py
    Opção: 4
    Projeto: App de controle de gastos com cadastro de despesas e gráfico mensal, até sexta.
"""

import json
from datetime import datetime, timedelta

from backend import perfil
from backend.database import salvar_storypoints_eventos
from backend.story_points import criar_estimador
from destrava.agents.planejador import (
    AgentePlanejador,
    ErroPlanejador,
    PedidoNaoEntendido,
)
from destrava.agents.supervisor import AgenteSupervisor
from destrava.core import config
from destrava.core.dependencias import dependencias_da_tarefa
from destrava.core.intencao import classificar_confirmacao
from destrava.core.pomodoro import minutos_de_trabalho
from destrava.tools.criar import AgenteCriar
from destrava.tools.visualizar import AgenteVisualizar

SAIR = ("sair", "exit", "quit")
VOLTAR = ("voltar", "menu")

# Prazo usado quando o usuário só aperta Enter.
PRAZO_PADRAO_DIAS = 14
# Prazo provisório para o Planejador quando o texto não traz prazo (o mesmo do
# POST /projetos): o prazo só dá contexto ao plano; o real é pedido depois.
PRAZO_PROVISORIO_DIAS = 30

# Agentes que recebem e devolvem JSON: escolha -> (nome, classe, exemplo).
AGENTES = {
    "1": ("visualizar", AgenteVisualizar, '{"inicio": "...", "fim": "..."}'),
    "2": ("criar", AgenteCriar, '{"titulo": "...", "inicio": "...", "fim": "..."}'),
}

PLANEJADOR = "3"
PROJETO = "4"
SUPERVISOR = "5"


class _Sair(Exception):
    """O usuário digitou 'sair': encerra a CLI de qualquer ponto."""


def _ler(rotulo: str) -> str:
    """input() sem espaços nas pontas. 'sair' levanta _Sair."""
    texto = input(rotulo).strip()
    if texto.lower() in SAIR:
        raise _Sair()
    return texto


def _hoje():
    return datetime.now(config.FUSO).date()


# Instâncias reaproveitadas entre as opções: o RAG indexa uma vez, o modelo de
# story points carrega uma vez, e o Supervisor guarda a confirmação pendente.
_planejador: AgentePlanejador | None = None
_supervisor: AgenteSupervisor | None = None
_estimador = None
_estimador_indisponivel = False


def _obter_planejador() -> AgentePlanejador:
    global _planejador
    if _planejador is None:
        _planejador = AgentePlanejador()
    return _planejador


def _obter_supervisor() -> AgenteSupervisor:
    global _supervisor
    if _supervisor is None:
        _supervisor = AgenteSupervisor()
    return _supervisor


# ---------------------------------------------------------------------------
# 1 e 2: ferramentas da agenda (JSON)
# ---------------------------------------------------------------------------


def rodar_json(escolha: str) -> bool:
    """Pede um JSON, chama o agente escolhido e imprime o JSON de resposta.

    Returns:
        False se o usuário digitou 'sair'; True caso contrário.
    """
    nome, classe, exemplo = AGENTES[escolha]
    print(f"Agente {nome}. Cole um JSON {exemplo}\n")

    entrada = input("JSON: ").strip()

    if entrada.lower() in SAIR:
        return False
    if not entrada:
        return True

    try:
        resposta = classe().executar_json(entrada)
        print(json.dumps(resposta, ensure_ascii=False, indent=2, default=str))
    except Exception as erro:
        print(f"[erro] {erro}")

    return True


# ---------------------------------------------------------------------------
# 3: só o Planejador (JSON)
# ---------------------------------------------------------------------------


def rodar_planejador() -> bool:
    """Pede o projeto e o prazo, chama o planejador e imprime o plano em JSON.

    Diferente dos outros agentes, o planejador recebe texto livre e pode
    levantar exceção (ErroPlanejador, ErroLLM...), tratada aqui.

    Returns:
        False se o usuário digitou 'sair'; True caso contrário.
    """
    print("Agente planejador. Descreva o projeto em texto livre.\n")

    prazo = None

    while True:
        projeto = input("Projeto: ").strip()

        if projeto.lower() in SAIR:
            return False
        if not projeto:
            return True

        # O prazo é pedido uma vez; se o modelo não entender o projeto, só o
        # projeto é pedido de novo.
        if prazo is None:
            padrao = (_hoje() + timedelta(days=PRAZO_PADRAO_DIAS)).isoformat()
            prazo = input(f"Prazo (AAAA-MM-DD, Enter = {padrao}): ").strip() or padrao

            if prazo.lower() in SAIR:
                return False

        print("\nPlanejando... (na primeira vez a base é indexada, e pode demorar)\n")

        try:
            plano = _obter_planejador().executar(projeto, prazo)
            print(json.dumps(plano, ensure_ascii=False, indent=2))
        except PedidoNaoEntendido as erro:
            # O modelo não entendeu o pedido: mostra a orientação e pede de novo.
            print(f"{erro}\n")
            continue
        except ErroPlanejador as erro:
            # O modelo respondeu, mas fora do formato esperado: mostra o que veio.
            print(f"[resposta fora do contrato] {erro}")
            print("Resposta original:")
            print(erro.resposta_original)
        except Exception as erro:
            print(f"[erro] {erro}")
        else:
            try:
                if _replanejar_etapas(projeto, prazo, plano["tarefas"], estimar=False):
                    print(json.dumps(plano, ensure_ascii=False, indent=2))
            except _Sair:
                return False

        return True


# ---------------------------------------------------------------------------
# Replanejar uma etapa (opções 3 e 4)
# ---------------------------------------------------------------------------


def _mostrar_tarefa(tarefa: dict, rotulo: str) -> None:
    dependencias = dependencias_da_tarefa(tarefa) or []
    depende = f", depende de {', '.join(map(str, dependencias))}" if dependencias else ""
    tempo = tarefa.get("tempo_estimado_minutos")
    tempo = f", ~{_duracao(tempo)}" if tempo else ""
    print(f"\n  {rotulo}: {tarefa['etapa']}. {tarefa['titulo']} [{tarefa['story_points']} SP{tempo}{depende}]")
    print(f"     Objetivo: {tarefa['objetivo']}")
    print(f"     Entregáveis: {tarefa['entregaveis']}")
    print(f"     Demonstração: {tarefa['demonstracao']}")


def _replanejar_etapas(projeto: str, prazo: str, tarefas: list[dict], estimar: bool) -> bool:
    """Deixa o usuário refazer etapas do plano, uma por vez, dizendo o que não ficou bom.

    A nova versão substitui a anterior em `tarefas` só depois de um "sim".
    Enter sem número segue em frente; Enter sem comentário cancela a etapa.

    Args:
        estimar: troca os story points do LLM pelos da rede neural (opção 4).

    Returns:
        True se alguma etapa foi trocada.

    Raises:
        _Sair: o usuário digitou 'sair'.
    """
    etapas = {tarefa["etapa"]: indice for indice, tarefa in enumerate(tarefas)}
    trocou = False
    while True:
        escolha = _ler("Replanejar alguma etapa? (número da etapa; Enter para seguir): ")
        if not escolha:
            return trocou
        if not escolha.isdigit() or int(escolha) not in etapas:
            print(f"Digite o número de uma etapa de 1 a {len(tarefas)}, ou Enter para seguir.")
            continue

        indice = etapas[int(escolha)]
        original = tarefas[indice]
        _mostrar_tarefa(original, "Etapa atual")
        feedback = _ler("\nO que não ficou bom? (Enter cancela): ")
        if not feedback:
            print("Ok, a etapa continua igual.\n")
            continue

        print("\nReplanejando a etapa...")
        try:
            nova = _obter_planejador().refazer_etapa(projeto, prazo, tarefas, original["etapa"], feedback)
        except ErroPlanejador as erro:
            print(f"[resposta fora do contrato] {erro}\n")
            continue
        except ValueError as erro:
            print(f"[erro] {erro}\n")
            continue
        except Exception as erro:
            print(f"[erro] O planejador não está disponível: {erro}\n")
            continue

        if estimar:
            estimar_story_points([nova])
        _mostrar_tarefa(original, "Antes ")
        _mostrar_tarefa(nova, "Depois")
        if _perguntar_sim_ou_nao("\nUsar a nova versão? (sim/não): "):
            tarefas[indice] = nova
            trocou = True
            print(f"Etapa {nova['etapa']} substituída.\n")
        else:
            print("Ok, mantive a versão anterior.\n")


# ---------------------------------------------------------------------------
# 4: projeto completo (Planejador + story points + agenda)
# ---------------------------------------------------------------------------


def _prazo_do_texto(supervisor: AgenteSupervisor, texto: str) -> str | None:
    """Prazo escrito no texto, em AAAA-MM-DD, ou None (sem prazo, inválido ou passado)."""
    try:
        prazo = supervisor.interpretar_prazo(texto)
    except ValueError as erro:
        print(f"[prazo] {erro}")
        return None
    if prazo is None:
        return None
    if prazo < _hoje():
        print(f"[prazo] {prazo:%d/%m/%Y} já passou; vou perguntar a nova data.")
        return None
    return prazo.isoformat()


def _pedir_prazo(supervisor: AgenteSupervisor) -> str:
    """Pergunta o prazo até receber uma data válida no futuro."""
    padrao = _hoje() + timedelta(days=PRAZO_PADRAO_DIAS)
    while True:
        texto = _ler(
            f"Prazo de entrega (ex.: 20/12, até sexta, tenho uma semana; "
            f"Enter = {padrao:%d/%m/%Y}): "
        )
        if not texto:
            return padrao.isoformat()
        prazo = _prazo_do_texto(supervisor, texto)
        if prazo:
            return prazo
        print("Não entendi esse prazo. Tente de novo.")


def estimar_story_points(tarefas: list[dict]) -> None:
    """Troca os story points do LLM pelos da rede neural e calcula o tempo.

    Faz o mesmo que o POST /projetos. Se o modelo de story points não estiver
    disponível (sem torch e sem STORY_POINTS_URL, ou servidor fora do ar),
    avisa e mantém a estimativa do LLM, para a CLI seguir funcionando.
    """
    global _estimador, _estimador_indisponivel

    if _estimador is None and not _estimador_indisponivel:
        modo = f"remoto ({config.STORY_POINTS_URL})" if config.STORY_POINTS_URL else "local"
        print(f"Carregando o modelo de story points (modo {modo})...")
        try:
            _estimador = criar_estimador()
        except Exception as erro:
            _estimador_indisponivel = True
            print(f"[aviso] Modelo de story points indisponível: {erro}")

    if _estimador is not None:
        print("Estimando os story points das etapas...")
        try:
            for tarefa, pontos in zip(tarefas, _estimador.prever_lote(tarefas)):
                tarefa["story_points"] = pontos
        except Exception as erro:
            print(f"[aviso] Falha ao estimar os story points: {erro}")
            print("[aviso] Seguindo com a estimativa do LLM.")
    else:
        print("[aviso] Seguindo com a estimativa do LLM.")

    for tarefa in tarefas:
        tarefa["tempo_estimado_minutos"] = minutos_de_trabalho(tarefa)


def _duracao(minutos: int) -> str:
    horas, resto = divmod(int(minutos), 60)
    if not horas:
        return f"{resto} min"
    return f"{horas}h{resto:02d}" if resto else f"{horas}h"


def _mostrar_plano(tarefas: list[dict]) -> None:
    total = sum(t.get("tempo_estimado_minutos", 0) for t in tarefas)
    print(f"\nPlano com {len(tarefas)} etapas (~{_duracao(total)} de trabalho):\n")
    for tarefa in tarefas:
        dependencias = dependencias_da_tarefa(tarefa) or []
        depende = f", depende de {', '.join(map(str, dependencias))}" if dependencias else ""
        print(
            f"  {tarefa['etapa']}. {tarefa['titulo']} "
            f"[{tarefa['story_points']} SP, ~{_duracao(tarefa['tempo_estimado_minutos'])}{depende}]"
        )
        print(f"     Objetivo: {tarefa['objetivo']}")
        print(f"     Entregáveis: {tarefa['entregaveis']}")
        print(f"     Demonstração: {tarefa['demonstracao']}")
    print()


def _mostrar_eventos(eventos: list[dict]) -> None:
    print()
    for evento in eventos:
        inicio = datetime.fromisoformat(evento["inicio"])
        fim = datetime.fromisoformat(evento["fim"])
        if inicio.date() == fim.date():
            quando = f"{inicio:%d/%m %H:%M}-{fim:%H:%M}"
        else:
            quando = f"{inicio:%d/%m %H:%M} até {fim:%d/%m %H:%M}"
        print(f"  {quando}  {evento['titulo']}")
    print()


def _perguntar_sim_ou_nao(rotulo: str) -> bool:
    while True:
        resposta = classificar_confirmacao(_ler(rotulo))
        if resposta is not None:
            return resposta
        print("Responda 'sim' ou 'não'.")


def _planejar(texto: str, prazo: str | None) -> tuple[list[dict] | None, str]:
    """Chama o Planejador; se ele não entender, pede a descrição de novo.

    Returns:
        (tarefas, texto usado) ou (None, texto) se o plano falhou.
    """
    while True:
        prazo_planejamento = prazo or (
            _hoje() + timedelta(days=PRAZO_PROVISORIO_DIAS)
        ).isoformat()
        print("\nPlanejando... (na primeira vez a base é indexada, e pode demorar)")
        try:
            plano = _obter_planejador().executar(texto, prazo_planejamento)
            return plano["tarefas"], texto
        except PedidoNaoEntendido as erro:
            print(f"\n{erro}\n")
            texto = _ler("Projeto: ")
            if not texto:
                return None, texto
        except ErroPlanejador as erro:
            print(f"[resposta fora do contrato] {erro}")
            return None, texto
        except Exception as erro:
            # Ollama fora do ar, modelo não baixado etc. (503 no POST /projetos).
            print(f"[erro] O planejador não está disponível: {erro}")
            return None, texto


def rodar_projeto(texto: str | None = None) -> bool:
    """Planeja um projeto, estima as etapas e encaixa na agenda após confirmação.

    Args:
        texto: descrição já recebida (ex.: vinda do Supervisor). Sem ela, é pedida.

    Returns:
        False se o usuário digitou 'sair'; True caso contrário.
    """
    supervisor = _obter_supervisor()
    try:
        if texto is None:
            print(
                "Projeto completo. Descreva o projeto e, se quiser, o prazo na mesma frase\n"
                "(ex.: \"App de controle de gastos com cadastro de despesas e gráfico mensal, até sexta\").\n"
            )
            texto = _ler("Projeto: ")
        if not texto:
            return True

        prazo = _prazo_do_texto(supervisor, texto)
        tarefas, texto = _planejar(texto, prazo)
        if not tarefas:
            return True
        if prazo is None:
            # O texto pode ter sido refeito depois de um "não entendi".
            prazo = _prazo_do_texto(supervisor, texto)

        estimar_story_points(tarefas)
        _mostrar_plano(tarefas)

        # Sem prazo ainda, o Planejador usa o mesmo provisório do plano (só contexto).
        prazo_planejamento = prazo or (_hoje() + timedelta(days=PRAZO_PROVISORIO_DIAS)).isoformat()
        if _replanejar_etapas(texto, prazo_planejamento, tarefas, estimar=True):
            _mostrar_plano(tarefas)

        if prazo is None:
            prazo = _pedir_prazo(supervisor)
        print(f"Prazo: {datetime.fromisoformat(prazo):%d/%m/%Y}")

        if not _perguntar_sim_ou_nao("Encaixar as etapas na sua agenda? (sim/não): "):
            print("Ok, nada foi agendado.")
            return True

        print("\nConsultando os horários livres até o prazo...")
        try:
            previa = supervisor.preparar_agendamento(prazo, tarefas)
        except Exception as erro:
            print(f"[erro] Falha ao preparar o agendamento: {erro}")
            return True

        if previa.get("status") == "autorizacao_dia_inteiro":

            print(f"\n{previa.get('mensagem', '')}")

            autorizado = _perguntar_sim_ou_nao(
                "Permitir dias ocupados? (sim/não): "
            )

            previa = supervisor.confirmar_autorizacao_dia_inteiro(
                autorizado
            )

        print(f"\n{previa.get('mensagem', '')}")

        if previa.get("status") != "confirmacao":
            return True
        _mostrar_eventos(previa["dados"]["eventos"])

        confirmado = _perguntar_sim_ou_nao("Criar estes eventos no Google Agenda? (sim/não): ")
        if confirmado:
            print("Criando no Google Agenda...")
        resultado = supervisor.confirmar_agendamento(confirmado)
        print(resultado.get("mensagem", ""))

        # Associa os story points aos eventos criados (data/eventos.db), como o
        # backend faz: é isso que permite calibrar o tempo ao concluir uma etapa.
        dados = resultado.get("dados")
        if isinstance(dados, dict) and dados.get("eventos_criados"):
            salvar_storypoints_eventos(dados["eventos_criados"])
        return True
    except _Sair:
        # Não deixa uma prévia pendurada no Supervisor compartilhado.
        supervisor.cronograma_pendente = None
        supervisor.autorizacao_dia_inteiro_pendente = None
        supervisor.dias_inteiros_autorizados = []
        return False


# ---------------------------------------------------------------------------
# 5: Supervisor (texto livre)
# ---------------------------------------------------------------------------


def rodar_supervisor() -> bool:
    """Conversa com o Supervisor; pedidos de projeto vão para o fluxo da opção 4.

    Returns:
        False se o usuário digitou 'sair'; True ao voltar ao menu.
    """
    supervisor = _obter_supervisor()
    print(
        "Supervisor. Peça em texto livre: \"quais meus horários livres amanhã?\",\n"
        "\"crie dentista sexta das 15h às 16h\", \"apague o futebol de amanhã\" ou\n"
        "descreva um projeto com prazo. 'voltar' volta ao menu; 'sair' encerra.\n"
    )
    while True:
        try:
            pedido = _ler("Você: ")
        except _Sair:
            return False
        if pedido.lower() in VOLTAR:
            return True
        if not pedido:
            continue

        print("Pensando...")
        try:
            resposta = supervisor.executar(pedido)
        except Exception as erro:
            print(f"\n[erro] Falha no Supervisor: {erro}\n")
            continue

        # Mesmo roteamento do chat web (backend/chat.py, "pedir_projeto").
        if resposta.get("status") == "indisponivel" and resposta.get("acao") == "planejar":
            print("\nDestrava: Isso é um pedido de projeto. Vou chamar o Planejador.")
            if not rodar_projeto(pedido):
                return False
            print()
            continue

        print(f"\nDestrava: {resposta.get('mensagem', '')}\n")


# ---------------------------------------------------------------------------
# Menu
# ---------------------------------------------------------------------------


MENU = (
    "Opções: 1 = visualizar, 2 = criar, 3 = planejador (só o plano), "
    "4 = projeto (plano + agenda), 5 = supervisor (texto livre). "
    "Digite 'sair' para encerrar.\n"
)


def main():
    # Sono e calibração da última conta que entrou pelo site (data/perfis.json),
    # como o backend faz ao subir: o agendamento respeita o horário de sono.
    try:
        perfil.ativar_conta_salva()
    except Exception as erro:
        print(f"[aviso] Perfil não carregado; usando os padrões do config.py: {erro}")

    print(MENU)

    while True:
        escolha = input("Opção: ").strip().lower()

        if escolha in SAIR:
            break

        if escolha == PLANEJADOR:
            continuar = rodar_planejador()
        elif escolha == PROJETO:
            continuar = rodar_projeto()
        elif escolha == SUPERVISOR:
            continuar = rodar_supervisor()
        elif escolha in AGENTES:
            continuar = rodar_json(escolha)
        else:
            print("Opção inválida.\n")
            continue

        if not continuar:
            break

        print()


if __name__ == "__main__":
    main()
