# API do backend

> Documentação técnica do **estado atual**. Código em `backend/`. Para subir: `uvicorn backend.main:app` (veja o [README](../README.md)).

O frontend só fala com esta API. Erros de validação voltam como `422`; as rotas de agenda devolvem o envelope `RespostaAgente` ([`contrato.md`](contrato.md)).

## Login e agenda (`backend/calendario.py`)

| Rota | O que faz |
|---|---|
| `POST /auth/google/session` | Login: OAuth do Google (abre o navegador na primeira vez e salva `token_calendar.json`), registra o consentimento e ativa o perfil da conta |
| `POST /auth/logout` | Encerra a sessão no frontend (`204`); o token continua salvo |
| `GET /calendar/events` | Lista os eventos (padrão: de ontem até +60 dias; aceita `inicio` e `fim`) |
| `GET /calendar/events/{id}` | Um evento |
| `POST /calendar/events` | Cria (agente [Criar](criar.md)); aceita `recurrence` como lista RFC 5545 |
| `PUT /calendar/events/{id}` | Edita (agente [Editar](editar.md)); aceita `recurrence` como lista RFC 5545 |
| `DELETE /calendar/events/{id}` | Exclui (agente [Excluir](excluir.md)) |
| `POST /calendar/events/{id}/concluir` | Marca uma etapa do plano como concluída. Entrada: `{"tempo_gasto_minutos": 1 a 1440}`. O tempo entra na média de minutos por story point |

## Chat e agendamento do plano (`backend/chat.py`)

| Rota | O que faz |
|---|---|
| `POST /chat/stream` | Chat com o [Supervisor](supervisor.md). Entrada: `{"modelo", "sistema", "mensagens": [{"papel", "conteudo"}]}`. Saída: NDJSON |
| `POST /chat/confirmar` | Clique em Confirmar/Cancelar do cartão (ou Sim/Não). Entrada: `{"confirmado": true ou false, "valores"?: {"inicio": "2026-12-03T14:00", "fim": "2026-12-03T15:00"}}` (dia e horário corrigidos no cartão, no fuso do projeto). Saída: NDJSON; o cartão chega como `{"tipo": "pedir_formulario", "formulario": {...}}` em visualizar, criar, editar e excluir (antes de editar ou excluir, vem um cartão `{"acao": "buscar", "operacao", "titulo", "data", "hora"}` para confirmar qual evento procurar, respondido com `"valores": {"data": "2026-12-03", "hora": "10:45" ou ""}`; na edição, `inicio`/`fim` só quando o horário muda; em criar/editar, `sobreposicoes` lista os eventos que já ocupam parte do horário, sem impedir a confirmação). No chat web, texto digitado não confirma |
| `POST /chat/reiniciar` | Zera as confirmações pendentes (nova conversa) |
| `POST /projetos/agendar` | `{prazo, tarefas}`: classifica o prazo e devolve a prévia, sem criar nada |
| `POST /projetos/agendar/autorizar-dia-inteiro` | `{confirmado, dias?}`: responde à pergunta dos dias ocupados o dia inteiro (status `autorizacao_dia_inteiro`). `dias` são as datas `AAAA-MM-DD` liberadas (sem a lista, todas). Devolve a prévia; se a escolha mudar a classificação do prazo, vem `prazo_alterado: true` e `classificacao_original` |
| `POST /projetos/agendar/simular-dia-inteiro` | `{dias}`: classificação do prazo liberando só esses dias (o cartão chama a cada clique). Não responde à pergunta nem cria nada |
| `POST /projetos/agendar/confirmar` | `{confirmado}`: cria os eventos da prévia (ou cancela) |

Linhas do NDJSON de `/chat/stream`:

| `tipo` | Significado |
|---|---|
| `status` | Progresso antes da resposta |
| `token` | Pedaço do texto da resposta |
| `acao_agenda` | Evento criado, editado ou excluído. Em operações em lote, uma linha por evento concluído |
| `pedir_confirmacao` | Mostrar os botões Sim e Não |
| `quick_replies` | Mostrar botões de resposta para uma pergunta de esclarecimento (`opcoes: [...]`) |
| `sugerir_painel_manual` | A IA não fez o pedido (ex.: editar ou excluir); oferecer o painel Agenda |
| `pedir_projeto` | Pedido de plano sem projeto descrito: a próxima mensagem vai para o Planejador |
| `fim_conversa` | Pedido concluído: a próxima mensagem abre outra conversa |

## Planejador e prazos (`backend/main.py`)

| Rota | O que faz |
|---|---|
| `POST /projetos` | `{texto, prazo?}`: Planejador + story points ([`planejador.md`](planejador.md)). Erros: `422` (entrada ou prazo inválido, ou prazo que já passou), `502` (resposta da IA fora do contrato), `503` (Ollama ou serviço de story points fora do ar) |
| `POST /prazos/interpretar` | Lê um prazo escrito em texto ("até amanhã", "20/12") |
| `GET /calibracao`, `POST /calibracao` | As 10 tarefas da calibração e o envio dos tempos (minutos de cada tarefa; `null` = "Não sei" ou "Pular", que vale story points x 60 min). Sem mínimo de respostas |

## Perfil (`backend/perfil.py`)

| Rota | O que faz |
|---|---|
| `GET /perfil` | Perfil da conta (`?email=`): sono, hora livre (`min_free_slot_minutes`, `min_free_slot_configurado`), calibração e se o onboarding está pendente |
| `PUT /perfil/sono` | Salva a hora de dormir e de acordar (texto livre aceito) |
| `PUT /perfil/horarios-fixos` | Salva os horários fixos fora do sono (aula, trabalho...), que não estão no Google Agenda: `{"horarios": [{"nome"?: "Aula", "dias": [0, 2, 4], "inicio": "19:00", "fim": "22:30"}]}` (0 = segunda; fim antes do início vira a noite; lista vazia = "Não tenho"). O Supervisor avisa como sobreposição (`"fixo": true`) quando um evento cai neles |
| `PUT /perfil/hora-livre` | Salva `min_free_slot_minutes` (inteiro de 10 a 240): menor brecha da agenda que conta como horário livre. Sem esse campo no perfil, vale 30 |
| `POST /perfil/restaurar` | Volta sono (22h-6h), hora livre (30 min) e story point (60 min) aos valores de fábrica. Grava os padrões no perfil, então o chat não refaz as perguntas iniciais |
| `POST /perfil/interpretar` | Lê uma resposta do onboarding (`tipo`: `dormir`, `acordar`, `duracao` ou `minutos`). Resposta ambígua volta com `valor: null` e o que perguntar: `opcoes` (ex.: "10" para dormir → `["10:00", "22:00"]`) `sem_unidade` (ex.: "10" → minutos, horas ou dias?) ou `relogio` (ex.: "2:20" → `[2, 20]`: 2h20 ou 2 min e 20 s?). `duracao` (calibração) e `minutos` (hora livre) perguntam do mesmo jeito |

O perfil fica em `data/perfis.json` por e-mail, até o banco de dados dos story points ficar pronto.

## Serviço de story points (`backend/servidor_story_points.py`)

Roda no servidor de IA, separado do backend (ver "Servidor de IA compartilhado" no README): `GET /saude` e `POST /story-points`. Com `CHAVE_API_IA` definida, exige o cabeçalho `X-API-Key`.

## Como testar

```
python -m pytest tests/test_calendario_api.py tests/test_chat_stream.py tests/test_agendar_projeto_api.py tests/test_projetos_prazo.py tests/test_perfil.py tests/test_calibracao.py tests/test_servidor_ia.py
```
