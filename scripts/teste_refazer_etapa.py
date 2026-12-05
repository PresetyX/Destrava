"""Refaz uma etapa de um plano a partir do feedback do usuário, pelo terminal.

Lê os planos de um JSON, deixa escolher o projeto e a etapa, pede o que não
ficou bom e envia ao Planejador (PROMPT_PLANEJADOR_FEEDBACK). Mostra a etapa
antes e depois e, se o usuário aceitar, a nova versão substitui a anterior no
JSON.

Uso (na raiz do projeto, com o Ollama ligado):
    python -m scripts.teste_refazer_etapa
    python -m scripts.teste_refazer_etapa --arquivo outro.json
    python -m scripts.teste_refazer_etapa --prompt    -> mostra o prompt antes de enviar
    python -m scripts.teste_refazer_etapa --modelo gemma2:9b
"""

import argparse
import json
from pathlib import Path

from destrava.agents.planejador import AgentePlanejador, ErroPlanejador, montar_prompt_refazer
from destrava.core.llm_client import ErroLLM

ARQUIVO_PADRAO = Path(__file__).with_name("planos_exemplo.json")


def refazer_etapa(plano: dict, etapa: int, feedback: str, modelo: str | None = None,
                  mostrar_prompt: bool = False) -> dict:
    """Chama o AgentePlanejador.refazer_etapa com um plano do JSON."""
    if mostrar_prompt:
        print("\n" + "-" * 30 + " PROMPT " + "-" * 30)
        print(montar_prompt_refazer(plano["projeto"], plano["prazo"], plano["tarefas"], etapa, feedback))
        print("-" * 68)
    # O RAG não é usado para refazer uma etapa: nenhum índice é carregado.
    return AgentePlanejador().refazer_etapa(
        plano["projeto"], plano["prazo"], plano["tarefas"], etapa, feedback, modelo
    )


# ------------------------------------------------------------------ terminal

def mostrar_tarefa(tarefa: dict, rotulo: str = "") -> None:
    if rotulo:
        print(f"\n--- {rotulo} ---")
    dependencias = ", ".join(map(str, tarefa.get("dependencias") or [])) or "nenhuma"
    print(f"Etapa {tarefa['etapa']}: {tarefa['titulo']}  ({tarefa['story_points']} SP, depende de: {dependencias})")
    print(f"  Objetivo:     {tarefa['objetivo']}")
    print(f"  Entregáveis:  {tarefa['entregaveis']}")
    print(f"  Demonstração: {tarefa['demonstracao']}")


def escolher(pergunta: str, maximo: int) -> int | None:
    """Número de 1 a maximo, ou None para voltar."""
    while True:
        texto = input(pergunta).strip().lower()
        if texto in ("", "v", "voltar", "sair", "q"):
            return None
        if texto.isdigit() and 1 <= int(texto) <= maximo:
            return int(texto)
        print(f"Digite um número de 1 a {maximo} (ou Enter para voltar).")


def salvar(arquivo: Path, planos: list[dict]) -> None:
    arquivo.write_text(json.dumps(planos, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def loop_etapas(arquivo: Path, planos: list[dict], plano: dict, args) -> None:
    while True:
        print(f"\nPROJETO: {plano['projeto']}")
        for tarefa in plano["tarefas"]:
            print(f"  {tarefa['etapa']}. {tarefa['titulo']} ({tarefa['story_points']} SP)")

        etapa = escolher("\nEtapa para refazer (Enter para voltar): ", len(plano["tarefas"]))
        if etapa is None:
            return

        original = plano["tarefas"][etapa - 1]
        mostrar_tarefa(original, "ETAPA ATUAL")

        feedback = input("\nO que não ficou bom? ").strip()
        if not feedback:
            print("Sem feedback, nada a refazer.")
            continue

        print("\nRefazendo a etapa…")
        try:
            nova = refazer_etapa(plano, etapa, feedback, args.modelo, args.prompt)
        except (ValueError, ErroPlanejador, ErroLLM) as erro:
            print(f"FALHA: {erro}")
            continue

        mostrar_tarefa(original, "ANTES")
        mostrar_tarefa(nova, "DEPOIS")

        if input("\nSubstituir a etapa por esta versão? [s/N] ").strip().lower() in ("s", "sim"):
            plano["tarefas"][etapa - 1] = nova
            salvar(arquivo, planos)
            print(f"Etapa {etapa} substituída e salva em {arquivo.name}.")
        else:
            print("Mantida a versão anterior.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--arquivo", type=Path, default=ARQUIVO_PADRAO,
                        help=f"JSON com os planos (padrão: {ARQUIVO_PADRAO.name})")
    parser.add_argument("--prompt", action="store_true", help="mostra o prompt enviado")
    parser.add_argument("--modelo", help="tag do Ollama no lugar de config.MODELO")
    args = parser.parse_args()

    planos = json.loads(args.arquivo.read_text(encoding="utf-8"))

    while True:
        print("\nPROJETOS:")
        for numero, plano in enumerate(planos, start=1):
            print(f"  {numero}. {plano['projeto']}")
        escolhido = escolher("\nProjeto (Enter para sair): ", len(planos))
        if escolhido is None:
            return
        loop_etapas(args.arquivo, planos, planos[escolhido - 1], args)


if __name__ == "__main__":
    main()
