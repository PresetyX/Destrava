# Contratos dos agentes e ferramentas

> Documentação técnica do **estado atual**, conferida com o código. Quando o código e este documento discordarem, o código vale: abra uma correção aqui.

O Destrava tem dois tipos de componente:

| Tipo | Quem | Usa LLM? | Formato |
|---|---|---|---|
| **Ferramentas da agenda** | Visualizar, Criar, Editar, Excluir (`destrava/tools/`) | Não | Recebem JSON e devolvem o envelope `RespostaAgente` |
| **Agentes** | Planejador e Supervisor (`destrava/agents/`) | Sim (Ollama) | Formatos próprios, descritos nas seções 2 e 3 |

Há também o **serviço de story points** (seção 4), que roda fora dos agentes.

Sumário:

1. [Ferramentas da agenda](#1-ferramentas-da-agenda)
2. [Planejador](#2-planejador)
3. [Supervisor](#3-supervisor)
4. [Serviço de story points e `POST /projetos`](#4-serviço-de-story-points-e-post-projetos)
5. [Marcas gravadas no Google Agenda](#5-marcas-gravadas-no-google-agenda)
6. [Como testar](#6-como-testar)

---

## 1. Ferramentas da agenda

As quatro ferramentas são chamadas por `executar_json(entrada)`, **não usam LLM** e **não levantam exceção**: todo erro vira JSON. Quem interpreta texto livre e pede confirmação ao usuário é o Supervisor (ou o painel Agenda do frontend), **antes** da chamada.

### 1.1 Entrada

As datas seguem o ISO 8601. Sem fuso, valem no horário de `config.FUSO` (`America/Sao_Paulo`).

| Ferramenta | Modelo de entrada | Aceita string JSON? | Campos |
|---|---|---|---|
| Visualizar | `PedidoVisualizacao` (`core/models.py`) | Sim | `inicio`, `fim` (obrigatórios); `duracao_minima_minutos` (opcional, inteiro ≥ 0) |
| Criar | `PedidoCriacao` (`core/models.py`) | Sim | `titulo`, `inicio`, `fim` (obrigatórios); `descricao`, `local`, `meta` (opcionais) |
| Editar | `PedidoEdicao` (`tools/editar.py`) | Sim | `id` (obrigatório); `titulo`, `inicio`, `fim`, `descricao`, `local` (opcionais: só os enviados mudam) |
| Excluir | dict simples | **Não** (só `dict`) | `id` (obrigatório) |

Parâmetros extras do Visualizar (só por código, não pelo JSON):

```python
AgenteVisualizar().executar_json(entrada, incluir_ocupados=False, incluir_conflitos=False)
```

Exemplos:

```json
{"inicio": "2026-12-04T00:00:00-03:00", "fim": "2026-12-05T00:00:00-03:00"}
{"inicio": "2026-12-04", "fim": "2026-12-04", "duracao_minima_minutos": 60}
{"titulo": "Dentista", "inicio": "2026-12-15T15:00", "fim": "2026-12-15T16:00", "local": "Clínica"}
{"id": "abc123", "inicio": "2026-12-15T17:00", "fim": "2026-12-15T18:00"}
{"id": "abc123"}
```

### 1.2 Regras de validação

**Visualizar**

- `inicio` e `fim` com fuso os dois, ou sem fuso os dois. Só a data (`"2026-12-04"`) vale meia-noite.
- `fim` não pode ser anterior a `inicio`. Se for **igual**, o período vira o dia inteiro (`fim = inicio + 1 dia`).
- `duracao_minima_minutos` ausente: vale `config.DURACAO_MINIMA_LIVRE` (hora livre da conta ativa; 30 min se ela não escolheu).

**Criar**

- `titulo` obrigatório e não vazio (espaços nas pontas são removidos).
- `inicio` e `fim` obrigatórios, com `inicio` anterior a `fim`.
- Não cria evento no passado (`inicio` precisa ser depois de agora).
- Não verifica conflito com outros eventos (quem verifica é o Supervisor).

**Editar**

- `id` obrigatório e não vazio.
- `titulo`, se enviado, não pode ficar vazio.
- `inicio` e `fim` vêm **juntos**, com `inicio` anterior a `fim`.
- Não move o evento para o passado. Manter o horário atual de um evento que já passou continua permitido.
- Evento cancelado no Google é tratado como erro (`LookupError`).
- Sem nenhum campo para mudar, o Google não recebe PATCH: a resposta traz o evento como está.

**Excluir**

- `id` obrigatório: texto não vazio. Entrada que não é `dict` também cai em `id_invalido`.
- O evento precisa existir e não estar cancelado.

### 1.3 Saída: o envelope `RespostaAgente`

Todas as ferramentas devolvem o mesmo formato (`destrava/core/models.py`); só mudam `acao`, `dados` e os detalhes do `fluxo`.

```json
{
  "status": "sucesso",
  "acao": "agenda_visualizada",
  "periodo": {"inicio": "...", "fim": "...", "duracao_minutos": 1440.0},
  "dados": {"...": "específico de cada ferramenta"},
  "fluxo": {
    "inicio": {"etapa": "validacao",       "status": "ok", "detalhe": {}},
    "meio":   {"etapa": "google_calendar", "status": "ok", "detalhe": null},
    "fim":    {"etapa": "calculo",         "status": "ok", "detalhe": null}
  },
  "erro": null
}
```

| Campo | O que é |
|---|---|
| `status` | `sucesso` ou `erro` |
| `acao` | o que aconteceu (tabela 1.4) |
| `periodo` | `inicio`, `fim` (ISO 8601 com fuso) e `duracao_minutos`. `null` em erro de validação e sempre `null` no Excluir |
| `dados` | resultado da ferramenta (tabela 1.5). `null` em erro |
| `fluxo` | três etapas (`inicio`, `meio`, `fim`), cada uma com `etapa`, `status` (`ok`, `erro` ou `pendente`) e `detalhe` |
| `erro` | `{"tipo", "mensagem"}` ou `null` |

### 1.4 `acao` e etapas do `fluxo`

| Ferramenta | `acao` (sucesso / erro) | `inicio` | `meio` | `fim` |
|---|---|---|---|---|
| Visualizar | `agenda_visualizada` / `agenda_nao_visualizada` | `validacao` | `google_calendar` | `calculo` |
| Criar | `evento_criado` / `evento_nao_criado` | `validacao` | `google_calendar` | `conferencia` |
| Editar | `evento_editado` / `evento_nao_editado` | `validacao` | `google_calendar` | `conferencia` |
| Excluir | `evento_excluido` / `evento_nao_excluido` | `validacao` | `google_calendar` | `conferencia` |

`detalhe` de cada etapa no sucesso:

| Ferramenta | `inicio.detalhe` | `meio.detalhe` | `fim.detalhe` |
|---|---|---|---|
| Visualizar | `{"inicio", "fim"}` | `null` | `null` |
| Criar | `{"titulo", "inicio", "fim"}` | `{"evento_id"}` | `{"periodo_confere": true/false}` |
| Editar | `{"evento_id", "campos": [...]}` (campos do Google que mudam, ex.: `["end", "start"]`) | `{"evento_id"}` | `{"periodo_confere"}` só quando o horário mudou; senão `null` |
| Excluir | `null` | `{"evento_id"}` | `null` |

`periodo_confere: false` quer dizer que o Google gravou um horário diferente do pedido. A resposta continua `sucesso`: quem chama decide o que fazer.

### 1.5 `dados` no sucesso

**Visualizar**

```json
{
  "livres": [{"inicio": "...", "fim": "...", "duracao_minutos": 60.0}],
  "total_minutos_livres": 60.0,
  "ocupados": [{"id": "...", "titulo": "...", "inicio": "...", "fim": "...", "tipo": "evento"}],
  "conflitos": [{"ids_eventos": ["a", "b"], "inicio_sobreposicao": "...", "fim_sobreposicao": "..."}]
}
```

- `livres` e `total_minutos_livres` vêm sempre.
- `ocupados` só com `incluir_ocupados=True`. `tipo` é `evento`, `dia_inteiro` ou `sono` (o período de sono entra como bloco ocupado; o modelo `Bloco` também prevê `manual`).
- `conflitos` só com `incluir_conflitos=True`. Para saber os títulos, peça também `incluir_ocupados=True` e cruze pelos IDs.
- Eventos de dia inteiro aparecem em `ocupados`, mas só tiram horário livre se `config.DIA_INTEIRO_BLOQUEIA = True` (padrão `False`).

**Criar**

```json
{"evento": {"id": "...", "titulo": "...", "inicio": "...", "fim": "...", "link": "https://...",
            "descricao": "...", "local": "...", "meta": "..."}}
```

`descricao`, `local` e `meta` só aparecem se foram enviados.

**Editar**

```json
{"evento": {"id": "...", "titulo": "...", "inicio": "...", "fim": "...", "link": "...",
            "descricao": "", "local": "", "meta": "...", "concluido": true, "tempo_gasto_minutos": 90}}
```

O evento vem pelo `evento_resumido` (`tools/editar.py`): `descricao` e `local` sempre presentes (vazios se não houver); `meta`, `concluido` e `tempo_gasto_minutos` só quando existem no evento (seção 5). Em eventos de dia inteiro, `inicio` e `fim` são só a data.

**Excluir**

```json
{"evento_id": "...", "titulo": "..."}
```

### 1.6 Erros

| Situação | `fluxo` | `periodo` | `erro.tipo` | `erro.mensagem` |
|---|---|---|---|---|
| Pedido inválido (Visualizar, Criar) | `inicio` = `erro`; `meio` e `fim` = `pendente` | `null` | `ValidationError` | Texto do Pydantic (longo, com várias linhas) |
| Pedido inválido (Editar) | Igual | `null` | `ValidationError` | Mensagens limpas, sem o prefixo `Value error,` |
| ID inválido (Excluir) | Igual | `null` | `id_invalido` | Texto pronto para o usuário |
| Falha no Google (Visualizar, Criar) | `inicio` = `ok`; `meio` = `erro`; `fim` = `pendente` | Preenchido (o pedido era válido) | Nome da exceção (ex.: `HttpError`) | Texto da exceção |
| Falha no Google (Editar) | Igual | `null` | Nome da exceção (`HttpError`, `LookupError` para evento cancelado, `ValueError` para mover ao passado) | Texto da exceção |
| Falha no Google (Excluir) | Igual | `null` | Código: `nao_encontrado`, `sem_permissao`, `erro_google_calendar` ou `erro_inesperado` | Texto pronto para o usuário |

Pedido inválido nunca chama o Google, e nada é alterado na agenda.

```json
{
  "status": "erro",
  "acao": "evento_nao_criado",
  "periodo": null,
  "dados": null,
  "fluxo": {
    "inicio": {"etapa": "validacao",       "status": "erro",     "detalhe": null},
    "meio":   {"etapa": "google_calendar", "status": "pendente", "detalhe": null},
    "fim":    {"etapa": "conferencia",     "status": "pendente", "detalhe": null}
  },
  "erro": {"tipo": "ValidationError", "mensagem": "..."}
}
```

### 1.7 Funções auxiliares fora do envelope

| Função | Retorno | Uso |
|---|---|---|
| `AgenteVisualizar().executar(inicio, fim, duracao_minima=None)` | `{"ocupados", "livres", "conflitos", "total_minutos_livres", "total_minutos_ocupados"}`; levanta `ValueError` se `fim <= inicio` | `scripts/teste_visualizar.py` |
| `AgenteCriar().executar(dados)` | Evento bruto do Google; levanta exceção | Interno do Criar |
| `excluir_evento_agenda(id_evento)` | `{"sucesso", "codigo", "id_evento", "mensagem"}` e, no sucesso, `titulo` e `inicio` (o `start` bruto do Google) | Interno do Excluir |

---

## 2. Planejador

Código: `destrava/agents/planejador.py`. Prompt: `destrava/prompts/planejador.py`. Contexto: RAG da base `planejador`.

### 2.1 Entrada

```python
AgentePlanejador(rag=None).executar(projeto: str, prazo: str, modelo: str | None = None) -> dict
```

| Parâmetro | Regra |
|---|---|
| `projeto` | Texto não vazio |
| `prazo` | Data existente, escrita exatamente como `AAAA-MM-DD`. Não confere se está no futuro |
| `modelo` | Tag do Ollama; ausente: `config.MODELO` |

Entrada inválida levanta `ValueError`.

### 2.2 Saída

```json
{
  "tarefas": [
    {
      "etapa": 1,
      "titulo": "Paciente agenda uma consulta",
      "objetivo": "O paciente escolhe dia e horário e a consulta fica registrada.",
      "entregaveis": "tela de agendamento, rota POST /consultas, tabela de consultas",
      "demonstracao": "agendar uma consulta às 10h e ver a mensagem de horário ocupado ao repetir",
      "dependencias": [],
      "story_points": 5
    }
  ]
}
```

| Campo | Tipo | Regra |
|---|---|---|
| `etapa` | inteiro | Sequência 1..N, sem saltos, repetições ou troca de ordem |
| `titulo`, `objetivo`, `entregaveis`, `demonstracao` | texto | Não vazios nem só com espaços |
| `dependencias` | lista de inteiros | Etapas que precisam terminar antes desta (`[]` = nenhuma). Vem do palpite do LLM (seção 2.3) e o usuário pode editar no card do plano antes de agendar |
| `story_points` | inteiro ≥ 1 | Estimativa do LLM. Na API, é **substituída** pela rede neural (seção 4) |

Pelo menos uma tarefa. Campos extras são rejeitados (`extra="forbid"`, `strict=True`).

### 2.3 Resposta esperada do LLM

O esquema vai ao Ollama como `format`: a resposta é um `Plano` (`{"tarefas": [...]}`) **ou** `{"nao_entendi": true}`. No esquema do LLM a dependência ainda é **um número**, `dependencia` (`0` = nenhuma, ou a etapa de uma tarefa **anterior**, o que impede ciclos): é o palpite inicial. Depois de validado, o agente o converte em `dependencias` (`0` → `[]`, `n` → `[n]`; `core/dependencias.py`). Blocos ```` ```json ```` em volta da resposta são removidos antes da validação.

### 2.4 Pós-processamento em código

1. **Pergunta fora do assunto:** pedidos como "qual a receita de bolo?" (pergunta sem termo de software e sem pedido de projeto) levantam `PedidoNaoEntendido` **sem** chamar o LLM.
2. **Segunda chance:** se a etapa 1 for só configuração, ou se aparecer uma landing page que a entrada não pediu, o LLM recebe uma correção e responde de novo. A nova resposta só é usada se tiver menos problemas.
3. **Fusão da configuração:** se a etapa 1 continuar sendo só configuração, ela é fundida à etapa 2 (entregáveis e story points somados) e o plano é renumerado.

### 2.5 Erros

| Exceção | Quando | Na API (`POST /projetos`) |
|---|---|---|
| `ValueError` | Entrada inválida | `422` |
| `PedidoNaoEntendido` | O texto não descreve um projeto. A mensagem já é o texto final para o usuário | `200` com `{"tarefas": [], "nao_entendi": true, "mensagem": "..."}` |
| `ErroPlanejador` | Resposta fora do contrato (guarda `resposta_original`) | `502` |
| `ErroLLM` | Ollama fora do ar, modelo ausente, tempo esgotado | `503` |

---

## 3. Supervisor

Código: `destrava/agents/supervisor.py`. Prompt: `destrava/prompts/supervisor.py`. Comportamento geral em [`supervisor.md`](supervisor.md).

### 3.1 Métodos públicos

| Método | Entrada | Uso |
|---|---|---|
| `executar(pedido)` | Texto livre do chat | `backend/chat.py` (`/chat/stream`) |
| `confirmar_evento(confirmado, valores=None)` | `bool` e `{"inicio", "fim"}` opcionais | Confirmar/Cancelar do cartão de um evento avulso; `valores` corrige dia e horário |
| `confirmar_consulta(confirmado, valores=None)` | Idem | Cartão da consulta (só com `confirmar_visualizacao = True`, ligado no chat web) |
| `_confirmar_operacao_evento(confirmado, valores=None)` | Idem | Cartão de edição (com `valores`) ou exclusão |
| `preparar_agendamento(prazo, tarefas)` | Prazo `AAAA-MM-DD` e tarefas do Planejador | `POST /projetos/agendar` |
| `confirmar_autorizacao_dia_inteiro(autorizado, dias=None)` | `bool` e datas liberadas | `POST /projetos/agendar/autorizar-dia-inteiro` |
| `confirmar_agendamento(confirmado)` | `bool` | `POST /projetos/agendar/confirmar` |
| `interpretar_prazo(texto)` | Texto | Devolve `date` ou `None` (`core/prazo.py`, sem LLM) |
| `receber_planejamento(prazo, tarefas)`, `consultar_periodos_projeto(prazo, tarefas)` | Como `preparar_agendamento` | Passos internos do agendamento |
| `verificar_disponibilidade(evento)` | `{"inicio", "fim", ...}` | `True` se o horário continua livre |

Estado: o Supervisor guarda **uma** confirmação pendente por vez (`evento_pendente`, `operacao_pendente` ou `cronograma_pendente`) e não guarda histórico de conversa.

### 3.2 Interpretação do LLM (`InterpretacaoSupervisor`)

O LLM devolve um JSON com `acao`, `dados` e `pergunta`. O código valida tudo antes de agir.

| `acao` | `dados` esperados |
|---|---|
| `visualizar` | `{"inicio", "fim", "tipo"?}`. `tipo`: `livres` (padrão), `eventos` ou `conflitos`. Nenhuma outra chave |
| `criar` | Exatamente `{"titulo", "inicio", "fim"}` |
| `editar` | `{"titulo_evento", "data_evento": "AAAA-MM-DD", "hora_evento"?: "HH:MM", "alteracoes": {...}}`. `alteracoes` só com `titulo`, `inicio`, `fim`, `descricao`, `local` (`inicio` e `fim` juntos) |
| `excluir` | `{"titulo_evento", "data_evento", "hora_evento"?}` |
| `esclarecer` | Sem `dados`; `pergunta` diz o que falta |
| `planejar`, `fora_escopo` | Sem `dados` |

Antes do LLM, o código já resolve: confirmações pendentes ("sim"/"não"), números negativos em horários e prazos (viram `esclarecimento`) e pedidos de projeto (viram `indisponivel`, porque o plano vai pelo Planejador).

### 3.3 Resposta

```json
{"status": "confirmacao", "acao": "criar", "mensagem": "Confirma a criação de 'Dentista' ...?"}
```

| Campo | Sempre? | O que é |
|---|---|---|
| `status` | Sim | Tabela abaixo |
| `acao` | Sim | `visualizar`, `criar`, `editar`, `excluir`, `planejar`, `esclarecer`, `interpretar` (falha do LLM) ou `fora_escopo` |
| `mensagem` | Sim | Texto pronto para o usuário |
| `dados` | Não | Depende do caso (3.4 e 3.5) |
| `classificacao` | Só no agendamento | `tranquilo`, `corrido` ou `impossivel` |
| `periodo` | Só em `consultar_periodos_projeto` | O `periodo` devolvido pelo Visualizar |
| `encerrar_conversa` | Só em um caso | `true` quando há mais de um evento com o mesmo título e horário para editar: a edição deve ir para o painel |

| `status` | Significado |
|---|---|
| `sucesso` | Executado |
| `parcial` | Agendamento de plano: parte dos eventos foi criada antes de uma falha |
| `confirmacao` | Aguardando "sim" ou "não" |
| `esclarecimento` | Faltou informação; `mensagem` traz a pergunta |
| `cancelado` | O usuário respondeu "não"; nada mudou |
| `indisponivel` | Ação que o Supervisor não executa sozinho: `planejar` (quem chamou deve encaminhar o texto ao Planejador; o chat web e o `cli.py` fazem isso), `fora_escopo`, ou edição ambígua (`encerrar_conversa`) |
| `erro` | Falha ou pedido inválido; nada mudou (exceto em `parcial`) |

### 3.4 `dados` no chat

| Caso | `dados` |
|---|---|
| Visualizar, tipo `livres` | `dados` do Visualizar: `{"livres", "total_minutos_livres"}` |
| Visualizar, tipo `eventos` | `{"eventos": [Bloco, ...]}`, só `tipo` `evento` ou `dia_inteiro` (sem o sono) |
| Visualizar, tipo `conflitos` | `{"conflitos": [{"inicio_sobreposicao", "fim_sobreposicao", "eventos": [Bloco, ...]}]}` |
| Criar confirmado (`confirmar_evento(True)`) | O `evento` devolvido pelo Criar (`id`, `titulo`, `inicio`, `fim`, `link`, ...) **direto em `dados`** |
| Editar confirmado | `{"evento": {...}}` (formato do Editar) |
| Excluir confirmado | `{"evento_id", "titulo", "evento": {"id", "titulo", "inicio", "fim"}}` |

Regras do Supervisor para criar (além das do Criar): o horário precisa estar fora do sono da conta e livre na agenda; a disponibilidade é conferida de novo no "sim".

### 3.5 Agendamento de um plano

**Entrada** (`POST /projetos/agendar`): `{"prazo": "AAAA-MM-DD", "tarefas": [...]}`. Cada tarefa é validada por `TarefaPlanejador`:

| Campo | Obrigatório | Observação |
|---|---|---|
| `etapa` | Sim | Inteiro ≥ 0 (aceita 0, diferente do Planejador) |
| `titulo` | Sim | Texto não vazio |
| `dependencias` | Não | Lista de etapas **anteriores** que existem no plano (senão: `status: "erro"`). `[]` = pode entrar em qualquer ordem |
| `dependencia` | Não | Formato antigo (uma etapa, `0` = nenhuma), convertido em `dependencias`. Se as duas vierem, vale `dependencias` |
| `objetivo`, `entregaveis`, `demonstracao`, `story_points`, `tempo_estimado_minutos` | Não | Entram na descrição do evento; `story_points` define o tempo |

Campos extras são rejeitados. O prazo não pode ter passado.

**Encaixe em ordem livre** (`encaixar_tarefas_pomodoro`): as janelas livres são percorridas em ordem cronológica. Uma etapa só começa depois que **todas** as suas dependências terminaram (a última parte delas). Em cada brecha, entre as etapas liberadas, vale a ordem original e entra a primeira que **cabe inteira**; se nenhuma cabe, a primeira liberada ocupa o que der e continua na próxima brecha. Cada etapa usa uma janela no máximo uma vez (o Pomodoro não reinicia para pular pausas). Tarefa **sem** nenhum campo de dependência depende da anterior: planos antigos continuam em fila. Os eventos da prévia saem em ordem cronológica.

**Prévia** (`preparar_agendamento`), com `status: "confirmacao"`:

```json
{
  "status": "confirmacao",
  "acao": "planejar",
  "classificacao": "tranquilo",
  "mensagem": "Prazo TRANQUILO: ...",
  "dados": {
    "classificacao": "tranquilo",
    "eventos": [
      {"titulo": "[Destrava] Paciente agenda uma consulta (Pomodoro)",
       "inicio": "...", "fim": "...", "descricao": "Etapa 1 — ...", "story_points": 5}
    ],
    "pomodoros": [
      {"titulo": "[Destrava] ...",
       "sessoes": [{"tipo": "foco", "inicio": "...", "fim": "...", "duracao_minutos": 25}]}
    ]
  }
}
```

| `classificacao` | Quando | `status` | `dados.pomodoros` |
|---|---|---|---|
| `tranquilo` | Cabe com Pomodoro (25 min de foco, pausa de 5, pausa longa de 15 a cada 4 ciclos) | `confirmacao` | Sessões de cada evento (`tipo`: `foco`, `pausa_curta`, `pausa_longa`) |
| `corrido` | Só cabe sem Pomodoro | `confirmacao` | `[]` |
| `impossivel` | Não cabe nem sem Pomodoro | `erro` | Ausente; `dados` = `{"classificacao", "minutos_faltantes_minimos", "eventos": []}` |

Detalhes dos eventos da prévia:

- Tempo de trabalho de cada etapa: `story_points × MINUTOS_POR_STORY_POINT` (60 min, ou o tempo calibrado da conta); sem story points, 60 min.
- Uma etapa pode virar várias partes, em dias diferentes. O título ganha o sufixo da parte (`Parte 1/2`) e a descrição registra os minutos de trabalho da parte.
- Ficam sempre pelo menos 2 h livres por dia (`config.MINIMO_LIVRE_DIA`), e nada é marcado no horário de sono.

**Confirmação** (`confirmar_agendamento`):

| Resultado | `status` | `dados` |
|---|---|---|
| Todos criados | `sucesso` | `{"eventos_criados": [...]}` |
| "não" | `cancelado` | Ausente |
| Algum horário deixou de estar livre (conferido para **todos** antes de criar o primeiro) | `erro` | Ausente; nada é criado |
| Horário ocupado, falha do Criar ou do Google no meio da criação | `parcial` (ou `erro` se nenhum foi criado) | `{"eventos_criados": [...]}` com os que deram certo |
| O Google gravou um horário diferente do pedido (`periodo_confere: false`) | `parcial` | `{"eventos_criados": [...]}`; a criação para nesse evento |
| Sem prévia pendente (ou segundo "sim") | `erro` | Ausente |

Cada item de `eventos_criados` é o `evento` devolvido pelo Criar, mais `story_points` da etapa (`0` se a etapa não tinha). O backend grava essa associação em `data/eventos.db`.

---

## 4. Serviço de story points e `POST /projetos`

### 4.1 Serviço de story points (`backend/servidor_story_points.py`)

| Rota | Entrada | Saída |
|---|---|---|
| `GET /saude` | — | `{"status": "ok", "dispositivo": "cuda:0"}` |
| `POST /story-points` | `{"tarefas": [{"titulo", "objetivo", "entregaveis", "demonstracao"}, ...]}` (1 a 50; cada tarefa com algum texto) | `{"story_points": [5, 8, ...]}`, na mesma ordem |

Com `CHAVE_API_IA` definida, toda rota exceto `/saude` exige o cabeçalho `X-API-Key` (senão `401`). Campos extras das tarefas são ignorados.

### 4.2 Resposta de `POST /projetos`

Entrada: `{"texto": "...", "prazo"?: "AAAA-MM-DD", "modelo"?: "<id do seletor>"}`. O chat **sempre** manda `prazo`: antes de planejar, ele mostra um campo de data obrigatório (calendário), pré-preenchido com o prazo lido do texto por `POST /prazos/interpretar` ("Detectamos 23/12/2026, confira"), e o Planejador recebe a data confirmada nesse campo, mesmo que o texto diga outra. Enquanto o campo espera, o chat fica bloqueado: a pessoa envia a data ou clica em **Cancelar** (o projeto não é planejado). `prazo` fora do formato ou no passado devolve 422 e o Planejador não é chamado. Sem `prazo` (outros clientes da API), ele é lido do texto; sem prazo nenhum, o Planejador recebe um provisório de 30 dias.

```json
{
  "prazo": "2026-12-20",
  "tarefas": [
    {"etapa": 1, "titulo": "...", "objetivo": "...", "entregaveis": "...", "demonstracao": "...",
     "dependencias": [], "story_points": 5, "tempo_estimado_minutos": 300}
  ]
}
```

| Campo extra | Quando |
|---|---|
| `story_points` | Sempre substituído pela previsão da rede neural |
| `tempo_estimado_minutos` | `story_points × MINUTOS_POR_STORY_POINT` |
| `precisa_prazo: true` | O texto não tinha prazo (`prazo` volta `null`) |
| `nao_entendi: true` e `mensagem` | O Planejador não entendeu o pedido (`tarefas` vazia) |

---

## 5. Marcas gravadas no Google Agenda

O Destrava guarda dados próprios nos eventos para reconhecer as etapas de um plano depois:

| Onde | Chave / formato | Quem grava | Para que serve |
|---|---|---|---|
| Título | Prefixo `[Destrava]` e sufixo `(Pomodoro)` quando houver | Encaixe do plano | Identificar etapas do plano |
| `extendedProperties.private.meta` | Texto | Criar (campo `meta`) | Meta do plano a que o evento pertence |
| `extendedProperties.private.concluido` | `"true"` | `POST /calendar/events/{id}/concluir` | Etapa concluída (o evento não é excluído) |
| `extendedProperties.private.tempo_gasto_minutos` | Inteiro em texto | Mesma rota | Tempo real gasto, usado na média de minutos por story point |
| Descrição | Linhas `Trabalho estimado: N minutos.` e `Parte X/Y: N minutos de trabalho nesta parte.` | Encaixe do plano | Calcular a fração do trabalho de cada parte ao concluir |

Um evento é tratado como etapa do plano se o título começa com `[Destrava]` **ou** se tem `meta`. Ao concluir, as outras propriedades privadas são preservadas.

---

## 6. Como testar

```
python -m pytest tests/
```

| Arquivo | Cobre |
|---|---|
| `tests/test_agentes_json.py` | Envelope do Visualizar e do Criar (sucesso, validação, erro do Google) |
| `tests/test_calendario_api.py` | Editar e Excluir pelas rotas da agenda |
| `tests/test_concluir_tarefa.py` | Marcas de conclusão (seção 5) |
| `tests/test_planejador.py` | Contrato do Planejador e pós-processamento |
| `tests/test_supervisor*.py`, `tests/test_confirmacao_botoes.py`, `tests/test_correcoes.py` | Interpretação, confirmações e regressões do Supervisor |
| `tests/test_divisao_etapas.py` | Divisão de etapas em partes no encaixe Pomodoro |
| `tests/test_agendar_projeto_api.py`, `tests/test_projetos_prazo.py` | `POST /projetos` e o agendamento pela API |
| `tests/test_servidor_ia.py` | Serviço de story points (local e remoto) |

Os testes simulam o Google, o Ollama e o modelo de story points.
