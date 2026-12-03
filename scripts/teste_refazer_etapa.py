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

from pydantic import ValidationError

from destrava.agents.planejador import CAMPOS_TEXTO, Tarefa, remover_bloco_markdown
from destrava.core.llm_client import ErroLLM, perguntar
from destrava.prompts.planejador_feedback import PROMPT_PLANEJADOR_FEEDBACK

ARQUIVO_PADRAO = Path(__file__).with_name("planos_exemplo.json")

# Esquema enviado ao Ollama como `format`: a resposta é UMA tarefa.
ESQUEMA_TAREFA = Tarefa.model_json_schema()


# ------------------------------------------------------------------ montar o prompt

def dependencia_unica(tarefa: dict) -> int:
    """O prompt e o modelo Tarefa usam uma dependência só (0 = nenhuma).

    O plano salvo usa a lista "dependencias"; a maior delas é a mais próxima.
    """
    dependencias = tarefa.get("dependencias") or []
    return max(dependencias) if dependencias else 0


def tarefa_para_o_modelo(tarefa: dict) -> dict:
    """A tarefa no formato do JSON que o Planejador gera (campo "dependencia")."""
    return {
        "etapa": tarefa["etapa"],
        "titulo": tarefa["titulo"],
        "objetivo": tarefa["objetivo"],
        "entregaveis": tarefa["entregaveis"],
        "demonstracao": tarefa["demonstracao"],
        "dependencia": dependencia_unica(tarefa),
        "story_points": tarefa["story_points"],
    }


def montar_plano(tarefas: list[dict], etapa: int) -> str:
    """O PLANO do prompt: o que vem antes (pode usar) e depois (não usar nem repetir)."""
    anteriores = [t for t in tarefas if t["etapa"] < etapa]
    posteriores = [t for t in tarefas if t["etapa"] > etapa]

    linhas = ["Etapas anteriores (já existem, pode usar):"]
    linhas += [f"{t['etapa']}. {t['titulo']}: {t['entregaveis']}" for t in anteriores] or ["(nenhuma)"]
    linhas += ["", f"Etapa a refazer: {etapa}", ""]
    linhas += ["Etapas posteriores (ainda não existem, não use nem repita):"]
    linhas += [f"{t['etapa']}. {t['titulo']}" for t in posteriores] or ["(nenhuma)"]
    return "\n".join(linhas)


def montar_prompt(plano: dict, etapa: int, feedback: str) -> str:
    tarefa = plano["tarefas"][etapa - 1]
    entrada = json.dumps({"projeto": plano["projeto"], "prazo": plano["prazo"]}, ensure_ascii=False)
    return PROMPT_PLANEJADOR_FEEDBACK.format(
        entrada=entrada,
        plano=montar_plano(plano["tarefas"], etapa),
        etapa=json.dumps(tarefa_para_o_modelo(tarefa), ensure_ascii=False, indent=2),
        feedback=feedback,
    )


# ------------------------------------------------------------------ chamar e validar

def validar_etapa(resposta: str, original: dict) -> dict:
    """Converte a resposta em uma tarefa no formato do plano salvo.

    Raises:
        ValueError: a resposta não é uma tarefa válida.
    """
    try:
        dados = json.loads(remover_bloco_markdown(resposta))
        nova = Tarefa.model_validate(dados).model_dump()
    except (json.JSONDecodeError, ValidationError) as erro:
        raise ValueError(f"Resposta inválida do Planejador: {erro}") from erro

    for campo in CAMPOS_TEXTO:
        if not nova[campo].strip():
            raise ValueError(f"A nova etapa veio com {campo} vazio.")

    # O número da etapa não muda, mesmo que o modelo erre.
    nova["etapa"] = original["etapa"]
    nova.pop("dependencia")
    # As dependências que o usuário já tinha (e pode ter editado) continuam valendo.
    nova["dependencias"] = list(original.get("dependencias") or [])
    return nova


def refazer_etapa(plano: dict, etapa: int, feedback: str, modelo: str | None = None,
                  mostrar_prompt: bool = False) -> dict:
    prompt = montar_prompt(plano, etapa, feedback)
    if mostrar_prompt:
        print("\n" + "-" * 30 + " PROMPT " + "-" * 30)
        print(prompt)
        print("-" * 68)
    opcoes = {"modelo": modelo} if modelo else {}
    resposta = perguntar(prompt, formato=ESQUEMA_TAREFA, **opcoes)
    return validar_etapa(resposta, plano["tarefas"][etapa - 1])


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
        except (ValueError, ErroLLM) as erro:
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
