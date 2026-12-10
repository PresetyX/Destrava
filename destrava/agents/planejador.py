# Converte os dados enviados ao modelo e a resposta dele para o formato JSON.
import json
import re
from datetime import date
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from destrava.core.dependencias import com_lista_de_dependencias, dependencias_da_tarefa
from destrava.core.intencao import normalizar, pede_projeto
from destrava.core.llm_client import ErroLLM, perguntar
from destrava.prompts.planejador import PROMPT_PLANEJADOR
from destrava.prompts.planejador_feedback import PROMPT_PLANEJADOR_FEEDBACK
from destrava.rag import obter_rag


class Tarefa(BaseModel):
    # Define o contrato de uma tarefa retornada pela IA. Campos extras são
    # rejeitados e os valores devem ter os tipos esperados, sem conversão automática.
    model_config = ConfigDict(extra="forbid", strict=True)

    # A etapa deve ser positiva; a sequência 1..N é conferida no agente.
    etapa: int = Field(ge=1)
    # Os campos de texto devem ter pelo menos um caractere.
    titulo: str = Field(min_length=1)
    objetivo: str = Field(min_length=1)
    entregaveis: str = Field(min_length=1)
    demonstracao: str = Field(min_length=1)
    # A etapa de uma tarefa anterior, ou 0 quando a tarefa não depende de nenhuma.
    # Que ela aponte para uma etapa anterior é conferido no agente. É o palpite
    # da LLM: a saída do agente o converte em "dependencias" (lista), que o
    # usuário pode editar antes de agendar (core/dependencias.py).
    dependencia: int = Field(ge=0)
    # O esforço estimado da tarefa, em story points.
    story_points: int = Field(ge=1)


# Campos de texto da tarefa que não podem ficar só com espaços.
CAMPOS_TEXTO = ("titulo", "objetivo", "entregaveis", "demonstracao")


class Plano(BaseModel):
    # O plano também rejeita campos extras e exige ao menos uma tarefa válida.
    model_config = ConfigDict(extra="forbid", strict=True)

    tarefas: list[Tarefa] = Field(min_length=1)


class NaoEntendi(BaseModel):
    # Saída de escape: o modelo não conseguiu interpretar o pedido.
    model_config = ConfigDict(extra="forbid", strict=True)

    nao_entendi: Literal[True]


# JSON Schema do Plano, gerado pelo Pydantic.
ESQUEMA_PLANO = Plano.model_json_schema()

# Esquema enviado ao Ollama como `format`: a resposta é um Plano ou um NaoEntendi.
ESQUEMA_RESPOSTA = TypeAdapter(Plano | NaoEntendi).json_schema()

# Esquema da resposta ao replanejar uma etapa: uma única Tarefa.
ESQUEMA_TAREFA = Tarefa.model_json_schema()

# Tamanho máximo do comentário do usuário ao replanejar uma etapa.
MAX_FEEDBACK = 1000


# Não continua o pedido anterior: a pessoa manda o projeto inteiro de novo.
MENSAGEM_NAO_ENTENDI = (
    "Não entendi o projeto. Para tentar de novo, envie um novo pedido completo, "
    "em uma única mensagem, descrevendo o projeto inteiro: o que o software faz, "
    "onde ele roda (web, celular, terminal…), quais funcionalidades você quer, "
    "as tecnologias (se tiver) e o prazo."
)


class PedidoNaoEntendido(Exception):
    # O modelo não entendeu o pedido. A mensagem já é o texto final para o usuário.
    def __init__(self):
        super().__init__(MENSAGEM_NAO_ENTENDI)


class ErroPlanejador(ValueError):
    # Guarda a resposta recebida para facilitar a análise quando a IA retorna
    # um JSON inválido ou um plano que não segue o contrato esperado.
    def __init__(self, mensagem: str, resposta_original: str):
        super().__init__(mensagem)
        self.resposta_original = resposta_original

def remover_bloco_markdown(texto: str) -> str:
    texto = texto.strip()
    linhas = texto.splitlines()

    if (
        len(linhas) >= 3
        and linhas[0].strip().lower() in ("```json", "```")
        and linhas[-1].strip() == "```"
    ):
        return "\n".join(linhas[1:-1]).strip()

    return texto

# Pergunta ou pedido de informação: não é projeto (decidido sem chamar a LLM).
_PERGUNTA = re.compile(
    r"^\W*(?:qual|quais|quem|quando|onde|como|por que|porque|o que|me (?:conte|diga|explique))\b"
)
_TERMOS_DE_SOFTWARE = re.compile(
    r"\b(app|aplicativo|sistema|site|plataforma|api|software|programa|jogo|game|dashboard|chatbot|bot"
    r"|projeto|tcc|mvp|tela|cadastr\w*)\b"
)
# Título que só prepara o ambiente. "Configurar alertas" é funcionalidade e não entra.
_SO_CONFIGURACAO = re.compile(
    r"^(?:configur\w*\s+(?:(?:o|do|de)\s+)?(?:inicial|ambiente|projeto)|configurar e conectar"
    r"|ambiente|setup|instal\w*\s+(?:(?:o|do|as|das)\s+)?(?:ambiente|dependencias)"
    r"|(?:inicializ|prepar|estrutur)\w*\s+(?:(?:o|do|a|da)\s+)?(?:inicial|ambiente|projeto)"
    r"|(?:criar|modelar) o banco)\b"
)


def _e_pergunta_fora_do_assunto(projeto: str) -> bool:
    t = normalizar(projeto)
    return (bool(_PERGUNTA.search(t)) and not _TERMOS_DE_SOFTWARE.search(t)
            and not pede_projeto(projeto))


def problemas_do_plano(tarefas: list[dict], projeto: str) -> list[str]:
    """Regras do prompt que o esquema não cobre e que o modelo costuma quebrar."""
    problemas = []
    if _SO_CONFIGURACAO.search(normalizar(tarefas[0]["titulo"]).strip()):
        problemas.append(
            "A etapa 1 é só configuração. Ela deve ser a menor funcionalidade completa "
            "que o usuário consegue usar, já incluindo o ambiente."
        )
    if not re.search(r"apresentacao|landing", normalizar(projeto)):
        texto = normalizar(" ".join(f"{t['titulo']} {t['entregaveis']}" for t in tarefas))
        if re.search(r"pagina de apresentacao|landing page", texto):
            problemas.append("Há uma página de apresentação que a ENTRADA não pediu. Remova.")
    return problemas


def fundir_configuracao(tarefas: list[dict]) -> list[dict]:
    """Junta uma etapa 1 que é só configuração à etapa 2 e renumera o plano.

    É a regra do prompt (a etapa 1 é uma funcionalidade que já inclui o ambiente)
    garantida em código quando o modelo insiste em separar.
    """
    if len(tarefas) < 2 or not _SO_CONFIGURACAO.search(normalizar(tarefas[0]["titulo"]).strip()):
        return tarefas
    configuracao, primeira, *resto = tarefas
    fundida = {
        **primeira,
        "etapa": 1,
        "entregaveis": f"{configuracao['entregaveis']}, {primeira['entregaveis']}",
        "dependencia": 0,
        "story_points": configuracao["story_points"] + primeira["story_points"],
    }
    # As etapas 1 e 2 viram a 1; as demais (e quem depende delas) sobem uma posição.
    renumeradas = [
        {**t, "etapa": t["etapa"] - 1,
         "dependencia": 0 if t["dependencia"] == 0 else max(1, t["dependencia"] - 1)}
        for t in resto
    ]
    return [fundida, *renumeradas]



# ---------------------------------------------------------------- replanejar uma etapa


def _dependencia_unica(tarefa: dict) -> int:
    """A dependência no formato do modelo (um número, 0 = nenhuma).

    O plano usa a lista "dependencias"; a maior delas é a etapa mais próxima.
    """
    dependencias = dependencias_da_tarefa(tarefa) or []
    return max(dependencias) if dependencias else 0


def _tarefa_para_o_modelo(tarefa: dict) -> dict:
    """A tarefa no mesmo formato do JSON que o Planejador gera (campo "dependencia")."""
    return {
        "etapa": tarefa["etapa"],
        "titulo": tarefa["titulo"],
        "objetivo": tarefa["objetivo"],
        "entregaveis": tarefa["entregaveis"],
        "demonstracao": tarefa["demonstracao"],
        "dependencia": _dependencia_unica(tarefa),
        "story_points": tarefa["story_points"],
    }


def montar_plano_para_refazer(tarefas: list[dict], etapa: int) -> str:
    """O PLANO do prompt: o que vem antes (pode usar) e depois (não usar nem repetir)."""
    anteriores = [t for t in tarefas if t["etapa"] < etapa]
    posteriores = [t for t in tarefas if t["etapa"] > etapa]

    linhas = ["Etapas anteriores (já existem, pode usar):"]
    linhas += [f"{t['etapa']}. {t['titulo']}: {t['entregaveis']}" for t in anteriores] or ["(nenhuma)"]
    linhas += ["", f"Etapa a refazer: {etapa}", ""]
    linhas += ["Etapas posteriores (ainda não existem, não use nem repita):"]
    linhas += [f"{t['etapa']}. {t['titulo']}" for t in posteriores] or ["(nenhuma)"]
    return "\n".join(linhas)


def montar_prompt_refazer(projeto: str, prazo: str, tarefas: list[dict], etapa: int, feedback: str) -> str:
    original = next(t for t in tarefas if t["etapa"] == etapa)
    entrada = json.dumps({"projeto": projeto.strip(), "prazo": prazo}, ensure_ascii=False)
    return PROMPT_PLANEJADOR_FEEDBACK.format(
        entrada=entrada,
        plano=montar_plano_para_refazer(tarefas, etapa),
        etapa=json.dumps(_tarefa_para_o_modelo(original), ensure_ascii=False, indent=2),
        feedback=feedback.strip(),
    )


def validar_etapa_refeita(resposta: str, original: dict) -> dict:
    """Converte a resposta do modelo na nova versão da etapa, no formato do plano.

    O número da etapa e as dependências vêm da etapa original: o modelo não muda
    a posição da etapa, e as dependências que o usuário editou no card continuam.

    Raises:
        ErroPlanejador: a resposta não é uma tarefa válida.
    """
    try:
        dados = json.loads(remover_bloco_markdown(resposta))
        nova = Tarefa.model_validate(dados).model_dump()
        for campo in CAMPOS_TEXTO:
            if not nova[campo].strip():
                raise ValueError(f"A nova versão da etapa veio com {campo} vazio.")
    except (ValueError, ValidationError) as erro:
        raise ErroPlanejador(f"Resposta inválida do Planejador: {erro}", resposta) from erro

    nova["etapa"] = original["etapa"]
    del nova["dependencia"]
    for chave in ("dependencias", "dependencia"):
        if chave in original:
            nova[chave] = original[chave]
    return com_lista_de_dependencias(nova)


class AgentePlanejador:
    def __init__(self, rag=None):
        # O RAG pode ser injetado (testes). Sem ele, usa a base "planejador",
        # criada só na primeira execução (indexar pode chamar o Ollama).
        self._rag = rag

    def executar(self, projeto: str, prazo: str, modelo: str | None = None) -> dict:
        # Impede o envio de uma descrição ausente, de outro tipo ou só com espaços.
        if not isinstance(projeto, str) or not projeto.strip():
            raise ValueError("Informe a descrição do projeto.")

        # Para este teste, o prazo deve chegar como AAAA-MM-DD.
        if not isinstance(prazo, str):
            raise ValueError("O prazo deve ser uma string AAAA-MM-DD.")

        try:
            # Verifica se o texto representa uma data existente no calendário.
            data_prazo = date.fromisoformat(prazo)
        except ValueError as erro:
            raise ValueError("Use o prazo no formato AAAA-MM-DD.") from erro

        # Exige a escrita exata AAAA-MM-DD, mesmo que o Python aceite outra forma.
        # Esta validação não verifica se o prazo está no futuro.
        if data_prazo.isoformat() != prazo:
            raise ValueError("Use o prazo no formato AAAA-MM-DD.")

        if _e_pergunta_fora_do_assunto(projeto):
            raise PedidoNaoEntendido()

        # Remove espaços nas pontas da descrição e serializa a entrada como JSON.
        # ensure_ascii=False mantém caracteres como acentos legíveis.
        entrada = json.dumps(
            {"projeto": projeto.strip(), "prazo": prazo},
            ensure_ascii=False,
        )

        # Busca na base do Planejador os trechos relevantes para o projeto e os
        # encaixa na lacuna {contexto} do prompt, junto com a {entrada}.
        # A descrição do projeto é a consulta feita ao RAG.
        rag = self._rag or obter_rag("planejador")
        prompt = rag.montar_prompt(
            projeto.strip(),
            template=PROMPT_PLANEJADOR,
            entrada=entrada,
        )
        # O esquema vai como `format` para o Ollama: a resposta já sai como JSON
        # com a chave "tarefas" (sete campos por tarefa) ou com "nao_entendi".
        # As regras que o esquema não cobre (etapas de 1 a N, dependência
        # anterior, textos só com espaços) continuam sendo conferidas abaixo.
        opcoes = {"modelo": modelo} if modelo else {}
        plano = self._validar(perguntar(prompt, formato=ESQUEMA_RESPOSTA, **opcoes))

        # Uma segunda chance quando o plano quebra uma regra do prompt. Se a nova
        # resposta não for melhor, fica a primeira (que já cumpre o contrato).
        problemas = problemas_do_plano(plano["tarefas"], projeto)
        if problemas:
            correcao = "\n\nCORREÇÃO: refaça o plano. " + " ".join(problemas)
            try:
                novo = self._validar(
                    perguntar(prompt + correcao, formato=ESQUEMA_RESPOSTA, **opcoes)
                )
            except (ErroPlanejador, PedidoNaoEntendido, ErroLLM):
                novo = None
            if novo and len(problemas_do_plano(novo["tarefas"], projeto)) < len(problemas):
                plano = novo
        # A LLM dá uma dependência por etapa ("dependencia"); daqui em diante o
        # plano usa a lista "dependencias", que o usuário pode editar no card.
        tarefas = fundir_configuracao(plano["tarefas"])
        return {"tarefas": [com_lista_de_dependencias(tarefa) for tarefa in tarefas]}

    def refazer_etapa(
        self,
        projeto: str,
        prazo: str,
        tarefas: list[dict],
        etapa: int,
        feedback: str,
        modelo: str | None = None,
    ) -> dict:
        """Gera uma nova versão de UMA etapa do plano a partir do comentário do usuário.

        Args:
            projeto: a descrição do projeto usada para planejar.
            prazo: AAAA-MM-DD (só contexto, como no plano).
            tarefas: o plano atual, no formato que `executar` devolve.
            etapa: o número da etapa a refazer.
            feedback: o que o usuário não gostou na etapa.

        Returns:
            A nova versão da etapa, no formato do plano (com "dependencias" da
            etapa original). Os story points são o palpite do LLM.

        Raises:
            ValueError: entrada inválida.
            ErroPlanejador: o modelo respondeu fora do contrato.
            ErroLLM: a chamada ao modelo falhou.
        """
        if not isinstance(projeto, str) or not projeto.strip():
            raise ValueError("Informe a descrição do projeto.")
        if not isinstance(prazo, str) or not prazo.strip():
            raise ValueError("Informe o prazo do projeto.")
        if not isinstance(feedback, str) or not feedback.strip():
            raise ValueError("Diga o que não ficou bom na etapa.")
        if len(feedback.strip()) > MAX_FEEDBACK:
            raise ValueError(f"O comentário pode ter até {MAX_FEEDBACK} caracteres.")
        if not isinstance(tarefas, list) or not tarefas:
            raise ValueError("O plano não tem etapas.")
        try:
            tarefas = sorted(tarefas, key=lambda t: t["etapa"])
            original = next((t for t in tarefas if t["etapa"] == etapa), None)
            if original is None:
                raise ValueError(f"A etapa {etapa} não existe no plano.")
            prompt = montar_prompt_refazer(projeto, prazo, tarefas, etapa, feedback)
        except (KeyError, TypeError) as erro:
            raise ValueError(f"O plano enviado está incompleto: falta {erro}.") from erro

        opcoes = {"modelo": modelo} if modelo else {}
        resposta = perguntar(prompt, formato=ESQUEMA_TAREFA, **opcoes)
        return validar_etapa_refeita(resposta, original)

    def _validar(self, resposta: str) -> dict:
        """Converte a resposta da LLM em um plano que cumpre o contrato.

        Raises:
            PedidoNaoEntendido, ErroPlanejador.
        """
        try:
            texto_json = remover_bloco_markdown(resposta)
            dados = json.loads(texto_json)

            # O modelo sinalizou que não entendeu o pedido: não há plano a validar.
            # PedidoNaoEntendido não é ValueError, então escapa do except abaixo.
            if isinstance(dados, dict) and "nao_entendi" in dados:
                NaoEntendi.model_validate(dados)
                raise PedidoNaoEntendido()

            plano = Plano.model_validate(dados)

            # Confere se a lista já está numerada de 1 até N, sem saltos,
            # repetições ou tarefas fora de ordem. Não reordena a resposta.
            etapas = [tarefa.etapa for tarefa in plano.tarefas]
            esperado = list(range(1, len(plano.tarefas) + 1))

            if etapas != esperado:
                raise ValueError(
                    "As etapas devem estar numeradas de 1 até N."
                )

            for tarefa in plano.tarefas:
                # min_length não rejeita espaços sozinhos; esta checagem cobre esse caso.
                for campo in CAMPOS_TEXTO:
                    if not getattr(tarefa, campo).strip():
                        raise ValueError(
                            f"A etapa {tarefa.etapa} possui {campo} vazio."
                        )

                # Uma tarefa só pode depender de uma etapa anterior a ela
                # (0 = sem dependência). Isso também impede ciclos.
                if tarefa.dependencia >= tarefa.etapa:
                    raise ValueError(
                        f"A etapa {tarefa.etapa} depende da etapa "
                        f"{tarefa.dependencia}, que não é anterior a ela."
                    )

        except (ValueError, ValidationError) as erro:
            raise ErroPlanejador(
                f"Resposta inválida do Planejador: {erro}",
                resposta,
            ) from erro

        # Converte o plano validado em um dicionário comum para quem chamou o agente.
        return plano.model_dump()
