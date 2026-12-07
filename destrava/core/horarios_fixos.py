"""Horários fixos: compromissos semanais que não estão no Google Agenda (aula, trabalho...).

Ficam no perfil da conta (backend/perfil.py) e valem enquanto ela está ativa em
config.HORARIOS_FIXOS. Cada bloco:

    {"nome": "Aula" (opcional), "dias": [0, 2, 4], "inicio": "19:00", "fim": "22:30"}

``dias``: 0 = segunda ... 6 = domingo (datetime.weekday()). Um bloco com o fim
antes do início vira o dia ("22:00" a "06:00": começa no dia marcado e termina
no seguinte).

Evento avulso (texto livre): o Supervisor trata um horário fixo como
sobreposição. Avisa no cartão de agendar ou editar e a pessoa decide se marca
mesmo assim.

Planejamento de projeto: um horário fixo é ocupado. As etapas nunca são
encaixadas nele (``descontar``), e o agendamento confirmado é recusado se uma
etapa cair num deles (``sobrepostos``).
"""

from datetime import date, datetime, time, timedelta
from typing import Any

from destrava.core import config

DIAS_DA_SEMANA = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
MAXIMO_DE_BLOCOS = 20
TAMANHO_MAXIMO_DO_NOME = 40


def validar_blocos(blocos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Confere e normaliza os blocos. Raises: ValueError com a mensagem para o usuário."""
    if len(blocos) > MAXIMO_DE_BLOCOS:
        raise ValueError(f"Cadastre no máximo {MAXIMO_DE_BLOCOS} horários fixos.")
    normalizados = []
    for numero, bloco in enumerate(blocos, start=1):
        dias = bloco.get("dias")
        if (not isinstance(dias, list) or not dias
                or any(isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6 for d in dias)):
            raise ValueError(f"Escolha pelo menos um dia da semana no horário fixo {numero}.")
        try:
            inicio = time.fromisoformat(str(bloco.get("inicio")))
            fim = time.fromisoformat(str(bloco.get("fim")))
        except ValueError as erro:
            raise ValueError(f"Informe o início e o fim do horário fixo {numero} (ex.: 19:00).") from erro
        if inicio == fim:
            raise ValueError(f"O início e o fim do horário fixo {numero} são iguais.")
        nome = str(bloco.get("nome") or "").strip()[:TAMANHO_MAXIMO_DO_NOME]
        normalizado = {"dias": sorted(set(dias)), "inicio": f"{inicio:%H:%M}", "fim": f"{fim:%H:%M}"}
        if nome:
            normalizado["nome"] = nome
        normalizados.append(normalizado)
    return normalizados


def _ocorrencia(bloco: dict[str, Any], dia: date) -> tuple[datetime, datetime]:
    inicio = datetime.combine(dia, time.fromisoformat(bloco["inicio"]), tzinfo=config.FUSO)
    fim = datetime.combine(dia, time.fromisoformat(bloco["fim"]), tzinfo=config.FUSO)
    if fim <= inicio:  # vira o dia
        fim += timedelta(days=1)
    return inicio, fim


def sobrepostos(inicio: datetime, fim: datetime, blocos: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Ocorrências dos horários fixos que se sobrepõem a [inicio, fim).

    Cada uma no formato das sobreposições do Supervisor, com "fixo": True:
    {"titulo", "inicio", "fim", "fixo"}.
    """
    blocos = config.HORARIOS_FIXOS if blocos is None else blocos
    inicio, fim = inicio.astimezone(config.FUSO), fim.astimezone(config.FUSO)
    encontrados = []
    # Começa um dia antes: um bloco que vira a noite pode alcançar o início.
    dia = inicio.date() - timedelta(days=1)
    while dia <= fim.date():
        for bloco in blocos:
            if dia.weekday() not in bloco["dias"]:
                continue
            a, b = _ocorrencia(bloco, dia)
            if a < fim and b > inicio:
                encontrados.append({"titulo": bloco.get("nome") or "Horário fixo",
                                    "inicio": a.isoformat(), "fim": b.isoformat(), "fixo": True})
        dia += timedelta(days=1)
    return sorted(encontrados, key=lambda ocorrencia: ocorrencia["inicio"])


def descontar(janelas: list[list[datetime]], blocos: list[dict[str, Any]] | None = None) -> list[list[datetime]]:
    """Tira das janelas livres [inicio, fim] as ocorrências dos horários fixos.

    Usado no planejamento: as etapas de um projeto não vão para um horário fixo.
    Uma janela cortada no meio vira duas.
    """
    blocos = config.HORARIOS_FIXOS if blocos is None else blocos
    if not blocos or not janelas:
        return [list(janela) for janela in janelas]
    resultado = []
    for inicio, fim in janelas:
        pedacos = [[inicio, fim]]
        for ocupado in sobrepostos(inicio, fim, blocos):
            a = datetime.fromisoformat(ocupado["inicio"])
            b = datetime.fromisoformat(ocupado["fim"])
            novos = []
            for x, y in pedacos:
                if b <= x or a >= y:
                    novos.append([x, y])
                    continue
                if x < a:
                    novos.append([x, a])
                if b < y:
                    novos.append([b, y])
            pedacos = novos
        resultado.extend(pedacos)
    return resultado
