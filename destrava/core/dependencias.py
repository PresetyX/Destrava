"""Dependências entre as etapas de um plano.

Formato atual: ``"dependencias": [1, 3]``, as etapas que precisam terminar
antes desta começar (``[]`` = pode começar já). O usuário edita essa lista no
card do plano antes de agendar.

Formato antigo, ainda aceito: ``"dependencia": 1`` (uma etapa só, 0 = nenhuma).
É o que o Planejador pede à LLM (o palpite inicial), e o que planos salvos
antes desta mudança trazem.

Sem nenhum dos dois campos, a etapa depende da anterior na lista: o encaixe
mantém a fila de antes.
"""

from typing import Any


def dependencias_da_tarefa(tarefa: dict[str, Any]) -> list[int] | None:
    """Etapas das quais a tarefa depende, sem repetição e em ordem crescente.

    Returns:
        A lista (vazia se não depende de nenhuma) ou None quando a tarefa não
        informa dependência.

    Raises:
        ValueError: valor fora do formato.
    """
    if tarefa.get("dependencias") is not None:
        valor = tarefa["dependencias"]
        if not isinstance(valor, list) or any(
            isinstance(etapa, bool) or not isinstance(etapa, int) or etapa < 1 for etapa in valor
        ):
            raise ValueError(
                f"As dependências da etapa {tarefa.get('etapa')} devem ser uma lista de etapas (números a partir de 1)."
            )
        return sorted(set(valor))

    legado = tarefa.get("dependencia")
    if legado is None:
        return None
    if isinstance(legado, bool) or not isinstance(legado, int) or legado < 0:
        raise ValueError(f"A dependência da etapa {tarefa.get('etapa')} deve ser um número inteiro.")
    return [] if legado == 0 else [legado]


def com_lista_de_dependencias(tarefa: dict[str, Any]) -> dict[str, Any]:
    """Cópia da tarefa no formato atual: ``dependencias`` no lugar de ``dependencia``."""
    dependencias = dependencias_da_tarefa(tarefa)
    nova = {chave: valor for chave, valor in tarefa.items() if chave != "dependencia"}
    if dependencias is not None:
        nova["dependencias"] = dependencias
    return nova


def validar_dependencias(tarefas: list[dict[str, Any]]) -> None:
    """Cada etapa só pode depender de etapas anteriores que existem no plano.

    "Só anteriores" também impede ciclos (A depende de B que depende de A).

    Raises:
        ValueError: com a mensagem para o usuário.
    """
    etapas = {tarefa.get("etapa") for tarefa in tarefas}
    for tarefa in tarefas:
        etapa = tarefa.get("etapa")
        for dependencia in dependencias_da_tarefa(tarefa) or []:
            if dependencia not in etapas:
                raise ValueError(f"A etapa {etapa} depende da etapa {dependencia}, que não existe no plano.")
            if not isinstance(etapa, int) or dependencia >= etapa:
                raise ValueError(f"A etapa {etapa} depende da etapa {dependencia}, que não é anterior a ela.")
