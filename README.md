# Destrava (Residence_AI_Challenge-2)

O **Destrava** é um assistente anti-procrastinação que planeja projetos e organiza o Google Agenda por chat. O usuário descreve o que quer fazer (ou um projeto com prazo) e o **Supervisor** interpreta o pedido, chama os agentes certos e só altera a agenda depois da confirmação.

**Testou?** Conta pra gente aqui: https://forms.gle/RN7twJSRi2Du1mKx9

> **Quer só rodar?** Vá direto para [Como rodar](#como-rodar). Há dois modos: [tudo na sua máquina](#modo-a-tudo-local) ou [usando o servidor de IA](#modo-b-usando-o-servidor-de-ia).

## Sumário

- [Visão geral](#visão-geral)
- [Arquitetura](#arquitetura)
- [Pré-requisitos](#pré-requisitos)
- [Credenciais do Google](#credenciais-do-google)
- [Como rodar](#como-rodar)
  - [Modo A: tudo local](#modo-a-tudo-local)
  - [Modo B: usando o servidor de IA](#modo-b-usando-o-servidor-de-ia)
  - [Subir o backend e o frontend](#subir-o-backend-e-o-frontend-os-dois-modos)
  - [Conferir se está tudo no ar](#conferir-se-está-tudo-no-ar)
- [Preparar o servidor de IA](#preparar-o-servidor-de-ia)
- [Usando o Destrava](#usando-o-destrava)
- [Variáveis de ambiente](#variáveis-de-ambiente)
- [API](#api)
- [CLI, scripts e testes](#cli-scripts-e-testes)
- [Modelo de story points](#modelo-de-story-points)
- [RAG e bases de conhecimento](#rag-e-bases-de-conhecimento)
- [Estrutura do projeto](#estrutura-do-projeto)
- [Configuração](#configuração)
- [Problemas comuns](#problemas-comuns)
- [Documentação](#documentação)

## Visão geral

O sistema tem três partes:

| Parte | O que é | Onde |
|---|---|---|
| Frontend | Interface web (Next.js 16, React 19, Tailwind 4, Zustand, Framer Motion): landing, login com Google, chat e painel Agenda | [`frontend/`](frontend/README.md) |
| Backend | API FastAPI que liga o frontend aos agentes, ao perfil e ao Google Agenda | `backend/` ([`docs/api.md`](docs/api.md)) |
| Agentes e IA | Ferramentas da agenda (JSON, sem LLM), Supervisor e Planejador (LLM no Ollama), RAG e estimativa de story points (BGE-M3 + rede neural PyTorch) | `destrava/`, `modelos/` |

| Ferramenta / Agente / módulo | Situação |
|---|---|
| Visualizar | Pronto: recebe um período em JSON e devolve horários livres; pelo chat, também consulta eventos marcados e conflitos (somente leitura) |
| Criar | Pronto: recebe título, início e fim em JSON e cria o evento |
| Editar | Pronto: recebe o ID do evento e os campos que mudam, em JSON (sem LLM) |
| Excluir | Pronto: recebe o ID do evento em JSON e exclui (a confirmação vem antes, no chat ou no painel) |
| Supervisor | Pronto: consulta horários livres, eventos e conflitos; cria, edita e exclui eventos pelo chat com confirmação por botões; classifica prazos e agenda planos de projeto com encaixe Pomodoro em ordem livre (o usuário marca no card de quais etapas cada uma depende) ([`docs/supervisor.md`](docs/supervisor.md)) |
| Planejador | Pronto: transforma a descrição de um projeto em etapas com story points, usando o RAG ([`docs/planejador.md`](docs/planejador.md)) |
| RAG (Supervisor e Planejador) | Pronto, com LangChain (chunking, embeddings, Chroma, BM25, prompt e geração). A base do Planejador tem 15 documentos; a do Supervisor ainda está vazia ([`docs/rag.md`](docs/rag.md)) |
| Story points | Pronto: BGE-M3 + MLP treinada (`modelos/rede_neural.pt`), rodando local ou no servidor de IA |
| Perfil e calibração | Pronto: horário de sono e minutos por story point de cada conta, ajustados pelo onboarding e pelas etapas concluídas |

O formato de entrada e de saída de cada agente está em [`docs/contrato.md`](docs/contrato.md).

## Arquitetura

```
┌──────────────── Sua máquina ─────────────────┐        ┌──── Servidor de IA (opcional, GPU) ────┐
│                                              │        │                                        │
│  Frontend Next.js  ──HTTP──▶  Backend FastAPI│        │  Ollama :11434                         │
│  localhost:3000              localhost:8000  │──LLM──▶│   gemma4 (chat) + nomic-embed-text     │
│                                │             │        │                                        │
│              Google Agenda ◀───┤ OAuth local │──SP───▶│  Story points :8001                    │
│     (credentials.json, token_*.json)         │        │   BGE-M3 + modelos/rede_neural.pt      │
│              RAG (Chroma + BM25, CPU)        │        │                                        │
└──────────────────────────────────────────────┘        └──────────── via Tailscale ─────────────┘
```

- **Modo A (tudo local):** Ollama e story points rodam na sua máquina. Não há servidor à direita.
- **Modo B (servidor de IA):** só a inferência (LLM, embeddings e story points) vai para um PC com GPU, acessado pela Tailscale. O **backend continua na sua máquina** porque o login do Google é um OAuth de aplicativo desktop: ele abre o navegador de quem roda o backend e grava os tokens ao lado do código.

## Pré-requisitos

| Item | Modo A (local) | Modo B (servidor de IA) |
|---|---|---|
| Python 3.10+ | Sim | Sim |
| Node.js 20+ e npm | Sim | Sim |
| Conta Google + `credentials.json` | Sim | Sim |
| [Ollama](https://ollama.com/download) | Sim | Não (fica no servidor) |
| `requirements-ia.txt` (torch, sentence-transformers) | Sim | Não |
| [Tailscale](https://tailscale.com/download) | Não | Sim |
| Espaço em disco para modelos | ~10 GB (Gemma + nomic + BGE-M3) | Nenhum |

## Credenciais do Google

1. No [Google Cloud Console](https://console.cloud.google.com/), crie um projeto e ative a **Google Calendar API**.
2. Configure a tela de consentimento OAuth e adicione o seu e-mail como usuário de teste.
3. Crie uma credencial **OAuth Client ID** do tipo **Desktop app** e baixe o arquivo JSON.
4. Salve o arquivo como `credentials.json` na **raiz do projeto** (ao lado deste README).

Na primeira execução, o navegador abre para você autorizar a agenda (leitura para o visualizar; escrita para criar, editar e excluir). Se aparecer "app não verificado", clique em **Avançado** e continue (o app está em modo de teste). Depois disso são criados `token_readonly.json` e `token_calendar.json`, e o login não é pedido de novo.

> `credentials.json`, `token*.json`, `consentimento.json` e a pasta `data/` estão no `.gitignore`. **Nunca** faça commit deles.

## Como rodar

Todos os comandos são executados **na raiz do projeto**. Escolha um modo, faça os passos dele e depois [suba o backend e o frontend](#subir-o-backend-e-o-frontend-os-dois-modos).

### Ambiente Python (os dois modos)

```bash
python -m venv .venv
source .venv/bin/activate          # Linux / macOS
# .venv\Scripts\activate           # Windows (PowerShell)

pip install -r requirements.txt
python -m nltk.downloader stopwords rslp   # dados do RAG em português (uma vez)
```

### Modo A: tudo local

Tudo roda na sua máquina, sem rede externa (exceto Google Agenda e downloads iniciais).

1. **Dependências pesadas da IA** (torch e sentence-transformers):

   ```bash
   pip install -r requirements-ia.txt
   ```

   Com GPU NVIDIA, instale antes o torch com CUDA: `pip install torch --index-url https://download.pytorch.org/whl/cu128`. Sem GPU, roda em CPU (mais lento).

2. **Ollama e modelos.** Com o [Ollama](https://ollama.com/download) instalado e aberto:

   ```bash
   ollama pull gemma4:e2b-it-q4_K_M    # Planejador, Supervisor e modelo padrão do chat
   ollama pull nomic-embed-text        # embeddings do RAG
   ```

   Os outros dois modelos do seletor do chat (`gemma4:12b-it-q4_K_M` e `gemma4:26b-a4b-it-q4_K_M`) são opcionais: baixe-os só se for escolhê-los na interface.

3. **Não defina** `OLLAMA_URL` nem `STORY_POINTS_URL`. Sem elas, o backend usa `http://localhost:11434` e carrega o modelo de story points na própria máquina (`modelos/rede_neural.pt`; na primeira vez o BGE-M3, ~2,3 GB, é baixado).

   > **Baixou o modelo com a tag curta?** Se você usou `ollama pull gemma4:e2b` em vez de `gemma4:e2b-it-q4_K_M`, o backend não encontra o modelo (HTTP 404), porque o padrão do código é a tag longa. Nesse caso, defina as duas variáveis abaixo no terminal do backend, **antes** do `uvicorn`:
   >
   > ```bash
   > export MODELO="gemma4:e2b"           # Planejador e Supervisor
   > export MODELO_GEMMA_2B="gemma4:e2b"  # opção "Gemma 4 E2B" do seletor do chat
   > ```
   >
   > (No PowerShell: `$env:MODELO = "gemma4:e2b"` e `$env:MODELO_GEMMA_2B = "gemma4:e2b"`.) Ou baixe a tag longa (`ollama pull gemma4:e2b-it-q4_K_M`) e não defina nada. Para conferir os nomes exatos dos modelos que você tem, rode `ollama list`.

Siga para [Subir o backend e o frontend](#subir-o-backend-e-o-frontend-os-dois-modos).

### Modo B: usando o servidor de IA

A inferência roda num PC com GPU que o time acessa pela Tailscale. Sua máquina não baixa modelos nem instala torch. (Se você é quem vai **preparar** o servidor, veja [Preparar o servidor de IA](#preparar-o-servidor-de-ia).)

1. **Só as dependências leves:** `pip install -r requirements.txt` (sem `requirements-ia.txt`).

2. **Tailscale.** Instale e entre na mesma tailnet do servidor. Teste o acesso:

   ```bash
   curl http://<ip-tailscale-do-servidor>:11434/api/tags
   curl http://<ip-tailscale-do-servidor>:8001/saude
   ```

3. **Variáveis de ambiente** (no mesmo terminal em que vai rodar o backend):

   Linux / macOS:

   ```bash
   export OLLAMA_URL="http://<ip-tailscale-do-servidor>:11434"
   export STORY_POINTS_URL="http://<ip-tailscale-do-servidor>:8001"
   export MODELO="gemma4:12b-it-q4_K_M"
   export CHAVE_API_IA="<a-chave-do-servidor>"   # só se o servidor usar chave
   ```

   Windows (PowerShell):

   ```powershell
   $env:OLLAMA_URL = "http://<ip-tailscale-do-servidor>:11434"
   $env:STORY_POINTS_URL = "http://<ip-tailscale-do-servidor>:8001"
   $env:MODELO = "gemma4:12b-it-q4_K_M"
   $env:CHAVE_API_IA = "<a-chave-do-servidor>"   # só se o servidor usar chave
   ```

   Para deixar fixo: `~/.bashrc`/`~/.zshrc` no Linux/macOS, ou `setx NOME valor` no Windows (abra um terminal novo depois). Os endereços **não** vão para o código nem para o repositório.

O índice do RAG (Chroma) é gerado na primeira execução com os embeddings do servidor e fica em `.rag_indices/` na sua máquina. Ele só é refeito quando a base de conhecimento ou o modelo de embeddings mudam.

### Subir o backend e o frontend (os dois modos)

**Terminal 1: backend.** Rode na **raiz do projeto** (`Residence_AI_Challenge-2/`), não dentro de `backend/`: com `cd backend`, os imports de `destrava` quebram. Ative o ambiente virtual e defina antes as variáveis do seu modo (no modo B, ou no modo A com a tag curta):

```bash
uvicorn backend.main:app --reload
```

A API sobe em `http://127.0.0.1:8000` (documentação interativa em `http://127.0.0.1:8000/docs`). Ao iniciar, o terminal mostra o modo:

```
Story points: modo local. LLM: gemma4:e2b-it-q4_K_M em http://localhost:11434.
Story points: modo remoto (http://100.x.y.z:8001). LLM: gemma4:12b-it-q4_K_M em http://100.x.y.z:11434.
```

**Terminal 2: frontend:**

```bash
cd frontend
cp .env.example .env.local      # Windows: copy .env.example .env.local
npm install
npm run dev
```

Abra **http://localhost:3000** (ou a porta que o Next.js mostrar; o CORS aceita qualquer porta de `localhost`). O endereço do backend vem de `NEXT_PUBLIC_API_URL` (padrão `http://localhost:8000`).

Para uma build de produção do frontend: `npm run build` e `npm run start`.

### Conferir se está tudo no ar

| Verificação | Comando | Esperado |
|---|---|---|
| Backend | `curl http://127.0.0.1:8000/` | `{}` |
| Configuração carrega | `python -c "from destrava.core import config; print(config.FUSO, config.OLLAMA_URL)"` | Fuso e endereço do Ollama |
| Ollama (modo A) | `curl http://localhost:11434/api/tags` | Lista com `gemma4` e `nomic-embed-text` |
| Servidor de IA (modo B) | `curl http://<ip>:8001/saude` | `{"status": "ok", "dispositivo": "cuda:0"}` |
| Testes | `python -m pytest tests/` | Todos passando (não precisam de Google nem Ollama) |

## Preparar o servidor de IA

Esta seção é só para quem vai manter o PC com GPU que atende o time no modo B.

| Onde | O que roda |
|---|---|
| **Servidor de IA** (PC com GPU) | Ollama (modelos `gemma4` do chat e `nomic-embed-text`) e o serviço de story points (BGE-M3 + `modelos/rede_neural.pt`) |
| **Máquina de cada pessoa** | Frontend, backend FastAPI, RAG (Chroma + BM25, em CPU) e agentes do Google Agenda, com o `credentials.json` e os `token_*.json` da própria conta |

### Com Docker (recomendado)

Ollama + story points, os dois na GPU, num Docker Compose: liga quando o time precisa e desliga para liberar a GPU. Não precisa instalar Ollama, Python nem torch no PC.

Requisitos: Docker com suporte à GPU NVIDIA ([Docker Desktop](https://www.docker.com/products/docker-desktop/) com WSL 2 no Windows, ou Docker + NVIDIA Container Toolkit no Linux) e driver NVIDIA atualizado. Para conferir:

```bash
docker run --rm --gpus all nvidia/cuda:12.8.1-base-ubuntu24.04 nvidia-smi
```

Na raiz do projeto:

```bash
docker compose -f docker-compose.servidor-ia.yml up -d --build
```

| Serviço | O que faz |
|---|---|
| `ollama` | Ollama na porta `11434`, com `OLLAMA_NUM_PARALLEL=2`, `OLLAMA_MAX_LOADED_MODELS=2`, `OLLAMA_KEEP_ALIVE=30m` e contexto de 8192 tokens |
| `baixar-modelos` | Baixa o que faltar e termina: `$MODELO`, os três modelos do seletor do chat (`gemma4:e2b-it-q4_K_M`, `gemma4:12b-it-q4_K_M`, `gemma4:26b-a4b-it-q4_K_M`) e `nomic-embed-text` |
| `story-points` | Serviço de story points na porta `8001` (imagem `destrava/story-points:local`, Python 3.11 + torch CUDA 12.8). Na primeira vez, baixa o BGE-M3 (~2,3 GB) |

A primeira subida demora (build da imagem com torch + dezenas de GB de modelos). Depois, os modelos ficam nos volumes `destrava-ia_ollama-modelos` e `destrava-ia_hf-cache`, e a subida leva segundos. A imagem só recebe o que está liberado no `.dockerignore`: nenhuma credencial do Google entra nela.

| Para | Comando |
|---|---|
| Ligar | `docker compose -f docker-compose.servidor-ia.yml up -d` |
| Ver se está pronto | `docker compose -f docker-compose.servidor-ia.yml ps` (o `story-points` deve ficar `healthy`) |
| Acompanhar os logs | `docker compose -f docker-compose.servidor-ia.yml logs -f ollama story-points` |
| Desligar (libera a GPU) | `docker compose -f docker-compose.servidor-ia.yml down` |
| Atualizar depois de mudar o código | `docker compose -f docker-compose.servidor-ia.yml up -d --build` |

Opções, definidas no terminal antes do `up` (nada fica salvo no repositório):

```bash
export CHAVE_API_IA="<chave>"          # story points passa a exigir X-API-Key
export MODELO="gemma4:12b-it-q4_K_M"   # modelo de chat extra para baixar
export IP_PUBLICACAO="<ip-tailscale>"  # abre as portas só na interface da Tailscale (recomendado)
export OLLAMA_NUM_PARALLEL=1           # menos pedidos simultâneos, menos memória de GPU
```

(No PowerShell: `$env:NOME = "valor"`.)

Medido numa RTX 5070 Ti (16 GB), com `OLLAMA_NUM_PARALLEL=2`: o plano completo (Gemma 4 + RAG + story points) leva cerca de 25 s com os modelos carregados, e a GPU chega a ~14 GB. Não aumente o paralelismo com 16 GB. O primeiro pedido depois de ligar demora mais (~2 min), porque carrega os modelos na GPU.

> Se um Ollama instalado no sistema também estiver aberto, ele continua respondendo em `localhost:11434` neste PC (o do Docker atende pelo IP da rede). Para testar o do Docker no próprio PC, use o IP da Tailscale ou feche o outro Ollama.

Depois, configure a [rede](#rede-tailscale--firewall).

### Sem Docker

1. **Ollama.** Instale o [Ollama](https://ollama.com/download) e baixe os modelos:

   ```bash
   ollama pull gemma4:e2b-it-q4_K_M
   ollama pull gemma4:12b-it-q4_K_M
   ollama pull gemma4:26b-a4b-it-q4_K_M   # opcional, só se o time usar no seletor
   ollama pull nomic-embed-text
   ```

2. **Ollama atendendo a rede.** No Windows (PowerShell; feche o Ollama pela bandeja e abra de novo depois):

   ```powershell
   setx OLLAMA_HOST 0.0.0.0:11434
   setx OLLAMA_NUM_PARALLEL 2
   setx OLLAMA_MAX_LOADED_MODELS 2
   setx OLLAMA_KEEP_ALIVE 30m
   ```

   No Linux (serviço systemd): `sudo systemctl edit ollama`, adicione as mesmas variáveis como `Environment="OLLAMA_HOST=0.0.0.0:11434"` etc. e rode `sudo systemctl restart ollama`.

   - `OLLAMA_HOST=0.0.0.0:11434`: aceita conexões de outros PCs. Quem limita o acesso é o firewall.
   - `OLLAMA_NUM_PARALLEL=2`: atende duas pessoas ao mesmo tempo; o resto espera na fila. Com 16 GB, não passe disso.
   - `OLLAMA_MAX_LOADED_MODELS=2`: chat e embeddings carregados juntos.
   - `OLLAMA_KEEP_ALIVE=30m`: o modelo fica na GPU por 30 min depois do último uso (`-1` mantém para sempre).

3. **Serviço de story points**, num ambiente virtual próprio (a RTX 50xx precisa do CUDA 12.8+):

   ```bash
   pip install torch --index-url https://download.pytorch.org/whl/cu128
   pip install -r requirements.txt -r requirements-ia.txt
   python -c "import torch; print(torch.cuda.is_available())"
   uvicorn backend.servidor_story_points:app --host 0.0.0.0 --port 8001
   ```

   O serviço carrega o BGE-M3 e a rede neural **uma vez**, ao iniciar, e atende:

   - `GET /saude` → `{"status": "ok", "dispositivo": "cuda:0"}` (se aparecer `cpu`, o torch não tem CUDA).
   - `POST /story-points` com `{"tarefas": [{"titulo", "objetivo", "entregaveis", "demonstracao"}, ...]}` (até 50) → `{"story_points": [...]}`, na mesma ordem.

   Para exigir chave, defina `CHAVE_API_IA` antes de iniciar. Gere uma com `python -c "import secrets; print(secrets.token_urlsafe(32))"` e passe ao time por um canal privado, nunca pelo repositório.

### Rede: Tailscale + firewall

O Ollama e o serviço de story points **não têm login**. Eles só podem ficar acessíveis pela Tailscale:

- Instale a [Tailscale](https://tailscale.com/download) no servidor e em cada máquina do time, na mesma tailnet.
- Veja o IP do servidor com `tailscale ip -4` (algo como `100.x.y.z`) ou use o nome do MagicDNS.
- Libere as portas `11434` e `8001` **só para a faixa da Tailscale**:

  Windows (PowerShell como administrador):

  ```powershell
  New-NetFirewallRule -DisplayName "Destrava IA (Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 11434,8001 -RemoteAddress 100.64.0.0/10,fd7a:115c:a1e0::/48 -Action Allow
  ```

  Linux (ufw):

  ```bash
  sudo ufw allow in on tailscale0 to any port 11434 proto tcp
  sudo ufw allow in on tailscale0 to any port 8001 proto tcp
  ```

- **Não** faça port forward no roteador e não exponha as portas na internet. Para restringir mais, use as ACLs da Tailscale.

Sobre a `CHAVE_API_IA`: ela protege o serviço de story points. O Ollama não confere chave; o backend envia `Authorization: Bearer <chave>` ao Ollama, mas isso só tem efeito com um proxy na frente dele (Caddy, nginx) que exija o cabeçalho. Sem proxy, quem protege o Ollama é a Tailscale com o firewall.

## Usando o Destrava

### Login e consentimento

Na landing page, o usuário aceita os termos (modal de consentimento) e entra com o Google. O backend faz o OAuth (`POST /auth/google/session`), registra o consentimento em `consentimento.json` e ativa o perfil da conta.

### Primeira conversa: sono, hora livre e calibração

Na primeira vez que uma conta abre o chat, a IA faz três rodadas de perguntas antes de qualquer pedido (`frontend/src/services/onboarding.ts`):

1. **Sono:** que horas a pessoa dorme e acorda (texto livre: "11 da noite", "meia-noite", "7h30"). Fica salvo na conta (`PUT /perfil/sono`) e substitui `HORARIO_DORMIR`/`HORARIO_ACORDAR` do `config.py`: nada é agendado nesse período, inclusive para quem dorme depois da meia-noite.
1b. **Horários fixos:** depois do sono, o chat pergunta "Tem algum horário fixo em que você não pode, fora o sono?" e mostra um cartão para adicionar bloqueios (nome opcional, dias da semana e faixa de horário, que pode virar a noite, como 22:00–06:00). Ficam salvos na conta (`PUT /perfil/horarios-fixos`, campo `horarios_fixos`; "Não tenho" salva uma lista vazia), **não no Google Agenda**, e podem ser editados depois em **Horários fixos** no menu da conta. Quando um evento agendado ou editado pelo chat cai num deles, o cartão de confirmação avisa como sobreposição (com "horário fixo seu, que não está no Google Agenda") e a pessoa decide se agenda mesmo assim. No planejamento de um projeto, os horários fixos contam como ocupados: as etapas nunca são encaixadas neles e não há pedido de permissão (se o perfil mudar depois da prévia e uma etapa cair num deles, nada é criado).
2. **Hora livre:** o tempo mínimo de uma brecha na agenda para ela contar como horário livre (botões 15 min, 30 min, 45 min, 1 hora, ou qualquer valor de 10 a 240 min em texto livre). Fica salvo na conta (`PUT /perfil/hora-livre`, campo `min_free_slot_minutes`) e substitui `DURACAO_MINIMA_LIVRE` do `config.py`: brechas menores não aparecem como livres nem recebem tarefas do planejador. Contas que nunca responderam (ou que responderam "pular") ficam com 30 min.
3. **Calibração dos story points:** as 10 tarefas de `GET /calibracao` (story points conhecidos, de 1 a 13). Para cada uma a pessoa diz quanto tempo levaria ("2h", "90 min", "1 dia") ou usa os botões **Não sei** ou **Pular** (fazem o mesmo). Eles valem o padrão do dataset (story points da tarefa x 60 min), e não há mínimo de respostas: só pulando, a calibração termina com 60 min por story point. Na calibração e na hora livre, o chat não adivinha a unidade: um número solto ("10") faz perguntar se são minutos, horas (ou dias, na calibração), e um tempo no formato de relógio ("2:20") faz perguntar se são 2 horas e 20 minutos ou 2 minutos e 20 segundos. O backend descarta respostas mais de 3x fora da mediana e usa a média ponderada pelos pontos; o resultado vira o tempo de cada story point da conta.

Depois, "configurar sono", "configurar hora livre" e "calibrar" no chat refazem cada rodada; as mesmas opções ficam no menu da conta (canto superior direito), junto com **Restaurar padrões** (`POST /perfil/restaurar`: sono 22h-6h, hora livre 30 min e 60 min por story point, sem refazer as perguntas iniciais). O perfil fica em `data/perfis.json` (por e-mail); a migração para banco de dados está pendente (TODO em `backend/perfil.py`).

### Chat com o Supervisor

O chat (`POST /chat/stream`, resposta em NDJSON) consulta horários livres, eventos marcados e conflitos, e cria, edita ou exclui eventos. Antes de consultar, criar, editar ou excluir, o chat mostra um cartão de confirmação com o que entendeu ("Detectamos 03/12/2026, 14:00–16:00, confira"): o período da consulta e o dia e o horário do evento ficam em campos editáveis, e o chat fica bloqueado até a resposta (`POST /chat/confirmar`, com os valores corrigidos). Na consulta, o texto diz o que vai ser verificado e que ainda não foi ("Vou verificar na sua agenda quais horários estão livres no dia 04/12/2026, entre 00:00 e 23:59. Ainda não consultei..."), para o período da busca não ser lido como resultado. Para editar ou excluir, antes de procurar o evento o chat mostra o cartão de busca ("Para editar, primeiro preciso encontrar o evento Natação na sua agenda. Vou procurar no dia 03/12/2026, com início às 10:45. Ainda não procurei..."), com dia e hora de início editáveis (sem hora, procura no dia todo); só depois de encontrar o evento vem o cartão da edição ou da exclusão. A edição só mostra o calendário quando muda o horário (mudar só título, descrição ou local mostra apenas as mudanças) e a exclusão mostra só o evento. Os botões são **Agendar** / **Cancelar** na criação e **Confirmar** / **Cancelar** nas outras. Se o horário cair em outro evento, o cartão avisa a sobreposição e a pessoa decide se agenda (ou salva) mesmo assim; horário no passado ou no sono faz o cartão voltar com o motivo. Quando um pedido falha (evento não encontrado, dados incompletos, prazo impossível, erro de conexão), a resposta termina com **"Para tentar de novo, envie um novo pedido completo, em uma única mensagem"**, o que incluir e um exemplo, e a conversa se encerra: o Supervisor não guarda o pedido anterior. No projeto, o plano é respondido com **Confirmar plano** / **Cancelar plano** e a prévia na agenda com **Agendar** / **Cancelar**. O seletor do chat oferece três modelos: Gemma 4 E2B (leve, padrão), Gemma 4 12B e Gemma 4 26B A4B.

### Planejar um projeto

Escreva o projeto e, se quiser, o prazo na mesma mensagem: *"Quero criar um app de controle de gastos em React até amanhã"*. O prazo é lido do texto (`20/12`, `até amanhã`, `tenho uma semana`, `fim do mês`, `até sexta`...).

1. O **Planejador** divide o projeto em etapas (com o RAG) e o modelo de story points estima cada uma.
2. O **Supervisor** classifica o prazo (tranquilo, corrido ou impossível), encaixa as etapas nos horários livres em blocos Pomodoro, respeitando o sono e uma reserva mínima de 2 h livres por dia, e mostra a prévia (`POST /projetos/agendar`).
3. Se houver dias marcados como **ocupado o dia inteiro** (viagem, feriado) antes do prazo, o Supervisor não coloca etapas neles e pergunta quais dias podem ser usados, mostrando o prazo nos dois casos. Se a escolha mudar a classificação do prazo, a prévia avisa e pede para revisar (`POST /projetos/agendar/autorizar-dia-inteiro`). Criar ou editar um evento pelo chat num desses dias também pede permissão ("Agendar mesmo assim").
4. Só depois do "sim" os eventos são criados (`POST /projetos/agendar/confirmar`).

### Concluir uma etapa

Ao concluir uma etapa pelo painel Agenda, o frontend chama `POST /calendar/events/{id}/concluir` com `{"tempo_gasto_minutos": 90}`. O evento é marcado como concluído no Google Agenda (sem ser excluído) e o tempo real atualiza a média de minutos por story point em `data/historico.json`, usando os story points associados ao evento em `data/eventos.db`.

### Métricas e histórico no MLflow

O backend e os treinos registram runs no MLflow. Por padrão, os metadados ficam em `mlops/mlflow.db` (SQLite) e os arquivos dos modelos nos artefatos locais do MLflow (`mlruns/`). Cada treino registra erro por época e métricas em story points: MAE, RMSE, MdAE, MSLE, R², erro médio assinado e percentual dentro de ±1 ponto. R² só é registrado quando há ao menos duas amostras e os valores reais variam; MSLE requer valores reais não negativos. Erro assinado positivo indica subestimação. Essas métricas são calculadas sobre os dados usados no treino (*in-sample*), não são uma avaliação independente. No fine-tuning, o run também compara a rede global e a especializada sobre o mesmo dataset do usuário. Cada etapa concluída gera um run no experimento `monitoramento`, com pontos previstos/reais, erros absoluto/assinado e percentual, MdAE (igual ao erro absoluto de uma observação), MSLE e indicador de acerto dentro de ±1 ponto. R² não é definido para uma única etapa. O identificador especializado é pseudonimizado; descrições de tarefas e e-mails não são enviados.

Com as dependências de `requirements.txt` instaladas, inicie a interface na raiz do projeto:

```bash
mlflow ui --backend-store-uri sqlite:///mlops/mlflow.db --host 127.0.0.1 --port 5000
```

Abra `http://127.0.0.1:5000` para comparar runs e visualizar as métricas. Para usar outro armazenamento, configure `MLFLOW_TRACKING_URI` tanto no processo do backend/treino quanto no processo de `mlflow ui`.

## Variáveis de ambiente

Todas são opcionais. Sem elas, vale o padrão de `destrava/core/config.py` (tudo local).

| Variável | Padrão | Para que serve |
|---|---|---|
| `OLLAMA_URL` | `http://localhost:11434` | Endereço do Ollama (modo B: `http://<ip-tailscale>:11434`) |
| `MODELO` | `gemma4:e2b-it-q4_K_M` | Modelo do Planejador e do Supervisor (o chat usa o modelo do seletor) |
| `MODELO_GEMMA_2B`, `MODELO_GEMMA_4_12B`, `MODELO_GEMMA_4_26B` | `gemma4:e2b-it-q4_K_M`, `gemma4:12b-it-q4_K_M`, `gemma4:26b-a4b-it-q4_K_M` | Tag do Ollama de cada opção do seletor do chat |
| `MODELO_EMBEDDING` | `nomic-embed-text` | Modelo de embeddings do RAG |
| `STORY_POINTS_URL` | vazio (modo local) | Endereço do serviço de story points (`http://<ip-tailscale>:8001`). Vazio: o backend carrega o modelo localmente e **precisa** de `requirements-ia.txt` |
| `CHAVE_API_IA` | vazio (desligada) | Chave compartilhada: no servidor, exige `X-API-Key`; no backend, envia o cabeçalho |
| `TIMEOUT_LLM` | `300` | Segundos de espera pelo modelo. Com fila na GPU, aumente (ex.: `600`) |
| `TIMEOUT_STORY_POINTS` | `120` | Segundos de espera pelo serviço de story points |
| `MLFLOW_TRACKING_URI` | `sqlite:///mlops/mlflow.db` | URI do backend de tracking do MLflow |
| `NUM_CTX` | `8192` | Janela de contexto pedida ao Ollama. Use o mesmo valor em todo o time (um valor diferente faz o Ollama recarregar o modelo) |
| `TEMPERATURA_LLM` | `0` | Temperatura das respostas (0 deixa o JSON dos agentes mais estável) |
| `CORS_ORIGINS` | `http://localhost:3000,http://127.0.0.1:3000,http://localhost:3210` | Origens extras liberadas no backend, separadas por vírgula |
| `CORS_ORIGIN_REGEX` | qualquer porta de `localhost`/`127.0.0.1` | Regex de origens liberadas |
| `NEXT_PUBLIC_API_URL` (frontend, `.env.local`) | `http://localhost:8000` | Endereço do backend usado pelo navegador |

Variáveis só do Docker Compose do servidor: `IP_PUBLICACAO`, `OLLAMA_NUM_PARALLEL`, `OLLAMA_KEEP_ALIVE` (ver [Com Docker](#com-docker-recomendado)).

## API

Todas as rotas estão em [`docs/api.md`](docs/api.md). Resumo:

| Rota | Quem atende |
|---|---|
| `GET /` | Verificação simples (`{}`) |
| `POST /auth/google/session`, `POST /auth/logout` | Login: OAuth do Google e consentimento |
| `GET /calendar/events`, `GET /calendar/events/{id}` | Eventos do Google Agenda (padrão: ontem até +60 dias) |
| `POST /calendar/events`, `PUT /calendar/events/{id}`, `DELETE /calendar/events/{id}` | Agentes Criar, Editar e Excluir |
| `POST /calendar/events/{id}/concluir` | Conclui uma etapa do plano e atualiza a média de minutos por story point |
| `POST /chat/stream` | Chat com o Supervisor (NDJSON: `status`, `token`, `acao_agenda`, `pedir_confirmacao` com rótulos, `pedir_formulario`, `quick_replies`, `sugerir_painel_manual`, `pedir_projeto`, `fim_conversa`) |
| `POST /chat/confirmar`, `POST /chat/reiniciar` | Confirmar/Cancelar do cartão (ou Sim/Não); limpa confirmações pendentes |
| `POST /projetos` | Planejador + story points (`prazo` opcional) |
| `POST /prazos/interpretar` | Lê um prazo em texto ("até amanhã", "20/12") |
| `POST /projetos/agendar`, `POST /projetos/agendar/confirmar` | Classifica o prazo, mostra a prévia e cria os eventos |
| `GET /calibracao`, `POST /calibracao` | Tarefas de calibração e envio dos tempos |
| `GET /perfil`, `PUT /perfil/sono`, `PUT /perfil/hora-livre`, `PUT /perfil/horarios-fixos`, `POST /perfil/restaurar`, `POST /perfil/interpretar` | Perfil da conta e leitura das respostas do onboarding |

Erros do planejador voltam como `422` (entrada ou prazo inválido), `502` (resposta da IA fora do contrato) ou `503` (Ollama ou serviço de story points indisponível), com a mensagem em `detail`.

Exemplos (bash; no PowerShell troque `\` por `` ` `` no fim das linhas e use `curl.exe`):

```bash
# Planejar um projeto
curl -X POST http://127.0.0.1:8000/projetos \
  -H "Content-Type: application/json" \
  -d '{"texto":"Criar uma API de cadastro de alunos.","prazo":"2026-12-20"}'

# Perfil, sono e calibração
curl "http://127.0.0.1:8000/perfil?email=voce@gmail.com"
curl -X PUT http://127.0.0.1:8000/perfil/sono \
  -H "Content-Type: application/json" \
  -d '{"email": "voce@gmail.com", "dormir": "23:30", "acordar": "7h"}'
curl -X PUT http://127.0.0.1:8000/perfil/hora-livre \
  -H "Content-Type: application/json" \
  -d '{"email": "voce@gmail.com", "min_free_slot_minutes": 45}'
curl -X POST http://127.0.0.1:8000/calibracao \
  -H "Content-Type: application/json" \
  -d '[30, 70, null, 80, 50, 100, 60, 10, 40, 130]'
```

## CLI, scripts e testes

### CLI

```bash
python cli.py
```

| Opção | O que faz | Precisa de |
|---|---|---|
| `1` visualizar | Cole um JSON de período e veja os horários livres | Google |
| `2` criar | Cole um JSON de evento: **cria de verdade** na agenda | Google |
| `3` planejador | Só o plano, em JSON: descrição do projeto + prazo `AAAA-MM-DD` (Enter = daqui a 14 dias) | Ollama |
| `4` projeto | O mesmo fluxo do chat web: Planejador → story points da rede neural → prévia na agenda (tranquilo, corrido ou impossível) → cria os eventos só depois do "sim". O prazo é lido do texto ("até sexta", "tenho uma semana", "20/12") ou perguntado | Ollama, Google e modelo de story points |
| `5` supervisor | Conversa em texto livre: consultar horários, eventos e conflitos; criar, editar e excluir eventos (com confirmação). Pedidos de projeto ("quero criar um app de gastos até sexta") seguem para o fluxo da opção `4` | Ollama e Google |

Na opção `4`, se o modelo de story points não estiver disponível (sem `requirements-ia.txt` e sem `STORY_POINTS_URL`), a CLI avisa e segue com a estimativa do LLM. A CLI aplica o sono e a calibração da última conta que entrou pelo site, como o backend. Na opção `5`, `voltar` volta ao menu. Em qualquer ponto, `sair` encerra.

```json
{"inicio": "2026-12-04T00:00:00-03:00", "fim": "2026-12-05T00:00:00-03:00"}
{"titulo": "Dentista", "inicio": "2026-12-15T15:00", "fim": "2026-12-15T16:00"}
```

O segundo exemplo **cria o evento de verdade**. Datas sem fuso valem no horário de `config.FUSO`. As ferramentas da agenda (visualizar, criar, editar, excluir) devolvem o mesmo formato (`status`, `acao`, `periodo`, `dados`, `fluxo`, `erro`); pedido inválido ou falha no Google volta como `"status": "erro"` e não altera a agenda.

### Scripts de teste manual

Use `python -m` (e não `python scripts/arquivo.py`), senão aparece `ModuleNotFoundError: destrava`.

| Comando | O que faz | Google | Ollama |
|---|---|---|---|
| `python -m scripts.teste_visualizar [AAAA-MM-DD]` | Ocupados, livres e conflitos do dia (padrão: amanhã) e o JSON do contrato | Real (leitura) | Não |
| `python -m scripts.teste_criar` | Cria um evento num serviço simulado e mostra o que seria enviado | Simulado | Não |
| `python -m scripts.teste_criar_real` | Pede um JSON e só cria na agenda real se você digitar `CRIAR` | Real (escrita) | Não |
| `python -m scripts.teste_planejador` | Roda o Planejador em projetos de exemplo | Não | Sim |
| `python -m scripts.teste_planejador_sem_rag [--com-rag] [-p "..."] [-i] [--prompt]` | Compara o Planejador sem e com RAG | Não | Sim |
| `python -m scripts.teste_corte` | Diagnostica se o prompt do Planejador está sendo cortado pelo `NUM_CTX` | Não | Sim |
| `python -m scripts.teste_classificacao_prazo` | Cenários de classificação de prazo (tranquilo, corrido, impossível) | Simulado | Não |
| `python -m scripts.teste_supervisor_planejador` | Contrato etapa/título com Planejador simulado | Real (leitura) | Não |
| `python -m scripts.teste_supervisor_periodos` | Tarefas simuladas nos horários livres reais | Real (leitura) | Não |
| `python -m scripts.teste_supervisor_agendamento` | Planejador simulado, Visualizar real e Criar após confirmação | Real | Não |
| `python -m scripts.teste_supervisor_real` | Conversa interativa com o Supervisor (só cria após "sim") | Real | Sim |
| `python -m scripts.teste_rag supervisor "pergunta" [--prompt] [--responder]` | Mostra os trechos que o RAG devolve | Não | Opcional |
| `python -m scripts.avaliar_rag planejador` | Avalia o RAG com o ragas (notas de 0 a 1, LLM como juiz). Leva alguns minutos | Não | Sim |

### Testes automáticos

```bash
python -m pytest tests/
```

São 21 arquivos de teste cobrindo agentes, Supervisor, Planejador, RAG, API (agenda, chat, projetos, perfil, calibração) e o servidor de IA. Google e Ollama são simulados, então não precisam de `credentials.json` nem do Ollama; os testes do servidor de IA simulam a rede e o modelo, sem baixar o BGE-M3. A única exceção à internet: na primeira execução, o RAG baixa os dados do NLTK (`python -m nltk.downloader stopwords rslp` para baixar antes).

Frontend: `cd frontend && npm run typecheck`.

## Modelo de story points

Depois do Planejador, o texto de cada tarefa (título, objetivo, entregáveis e demonstração) passa pelo embedding multilíngue **BGE-M3** e por uma **MLP em PyTorch**. O valor de `story_points` sugerido pelo LLM é descartado e substituído pela previsão da rede.

O artefato `modelos/rede_neural.pt` contém o `state_dict` da MLP, a PCA e o `StandardScaler` usados no treino. Ele é exportado pelo notebook de treino, que limpa o texto, gera embeddings BGE-M3, ajusta a PCA e o `StandardScaler` só no conjunto de treino (CSV com `title`, `description` e `storypoint`), treina a MLP e salva tudo nesse arquivo.

| Modo | Quando | O que precisa |
|---|---|---|
| Local | `STORY_POINTS_URL` vazio | `requirements-ia.txt`; o modelo é carregado ao iniciar o backend |
| Remoto | `STORY_POINTS_URL` definido | Só `httpx`; se o serviço estiver fora do ar, `POST /projetos` responde `503` |

### Treino manual da rede global

Diferente da rede especializada (que faz fine-tuning automático por usuário), **o treino da rede global é manual**. O dataset global é alimentado automaticamente apenas quando o usuário **conclui** uma etapa (`POST /calendar/events/{id}/concluir`), não ao criar ou editar projetos. O treino do modelo só ocorre quando disparado explicitamente.

**Como treinar/retrainar manualmente:**

```bash
# Ative o ambiente virtual e instale as dependências pesadas
source .venv/bin/activate
pip install -r requirements-ia.txt

# Rode o treino manual (usa mlops/global_dataset.csv)
python -c "
from mlops.global_training import treinar_modelo_global
treinar_modelo_global()
"
```

**O que o treino faz:**
1. Lê `mlops/global_dataset.csv` (colunas: `text`, `storypoints`, `created_at`)
2. Gera embeddings BGE-M3 (com cache em `mlops/embeddings_cache.npz`)
3. Ajusta PCA (64 componentes) e StandardScaler
4. Treina a MLP (16 épocas, AdamW, lr=1e-3, dropout=0.1)
5. Salva o modelo em `modelos/rede_neural.pt` com todos os parâmetros de pré-processamento
6. Atualiza `mlops/global_metadata.json` com metadados do treino

**Quando retreinar:**
- Após adicionar muitas novas amostras ao dataset global
- Quando o desempenho do modelo cair (verifique via `GET /modelo-global/status`)
- Periodicamente (ex.: semanal/quinzenal em produção)

**Endpoint de status:**
```bash
curl http://127.0.0.1:8000/modelo-global/status
```

Retorna:
```json
{
  "total_amostras": 1500,
  "modelo_disponivel": true,
  "atingiu_minimo": true,
  "treino_manual": true,
  "amostras_ultimo_treino": 1200,
  "novas_amostras_desde_treino": 300,
  "ultimo_treino_em": "2026-12-01T10:30:00+00:00",
  "config": { ... }
}
```

**Requisitos mínimos:** 50 amostras válidas (story points 1–30) no dataset para o primeiro treino.

## RAG e bases de conhecimento

Pipeline em LangChain: chunking por seções Markdown, embeddings no Ollama (`nomic-embed-text`), banco vetorial Chroma, busca híbrida (embeddings + BM25 com stopwords e stemmer RSLP em português) e montagem do prompt. Sem o modelo de embeddings, o RAG funciona só com BM25. Detalhes em [`docs/rag.md`](docs/rag.md).

| Base | Pasta | Conteúdo |
|---|---|---|
| Planejador | `destrava/rag/conhecimento/planejador/` | 15 documentos: padrões de divisão por tipo de projeto e planos de referência (4-by-4, CDC Shop, Chronopic, DUAT, eFarmers, ExamRush, MesclaInvest, NotaDez, OneSport, RentYourExpert, gerenciamento de demandas, monitoramento de sustentabilidade, votação digital, WattsUp) |
| Supervisor | `destrava/rag/conhecimento/supervisor/` | Vazia (aguardando conteúdo) |

Para adicionar conhecimento, coloque arquivos `.md` ou `.txt` na pasta da base. O índice em `.rag_indices/` é atualizado sozinho na próxima execução; pode ser apagado para recomeçar do zero.

## Estrutura do projeto

```
backend/
├── main.py                    API FastAPI: projetos, prazos, agendamento de planos e calibração
├── chat.py                    /chat/stream, /chat/confirmar e /chat/reiniciar (Supervisor, NDJSON)
├── calendario.py              login Google, consentimento e CRUD de eventos (/auth/*, /calendar/events)
├── perfil.py                  perfil da conta: sono, hora livre e calibração (/perfil)
├── history_models.py          modelos do histórico de tarefas concluídas
├── database.py                story points associados aos eventos (data/eventos.db)
├── story_points.py            estimador de story points: local (torch) ou cliente HTTP do servidor de IA
└── servidor_story_points.py   serviço de story points do servidor de IA (GET /saude, POST /story-points)
destrava/
├── agents/                    planejador.py e supervisor.py (usam LLM)
├── tools/                     visualizar.py, criar.py, editar.py, excluir.py (JSON, sem LLM)
├── core/                      config, google_client, llm_client, agenda_engine, models, prazo,
│                              horario, intencao, pomodoro, encaixe_pomodoro
├── rag/                       chunker, texto, banco_vetorial, indice, recuperador, rag
│   └── conhecimento/          bases de conhecimento (planejador/, supervisor/)
└── prompts/                   prompts do Supervisor, do Planejador e do RAG
frontend/
├── src/app/                   rotas: / (landing) e /chat
├── src/components/            landing, chat, sidebar (painel Agenda) e ui
├── src/services/              chamadas HTTP, onboarding e fluxo do planejador no chat
├── src/store/                 estado (Zustand): auth, chat, calendar, ui, toast
├── src/hooks/, src/lib/       foco/popovers; tipos, modelos, formatação, termos
└── public/                    logo
modelos/rede_neural.pt         rede neural de story points (MLP + PCA + scaler)
docker/story-points.Dockerfile imagem do serviço de story points (GPU)
docker-compose.servidor-ia.yml servidor de IA com Docker (Ollama + story points)
docs/                          documentação técnica (agentes, contrato JSON, API, RAG)
scripts/                       scripts de teste manual e avaliação (scripts/avaliacao/ tem o dataset do ragas)
tests/                         testes automáticos (Google e Ollama simulados)
cli.py                         linha de comando: visualizar, criar e planejador
requirements.txt               dependências leves (backend, RAG, Google)
requirements-ia.txt            dependências pesadas (torch, sentence-transformers, scikit-learn)
```

Gerados em tempo de execução (fora do Git): `data/` (perfis, histórico, `eventos.db`), `.rag_indices/`, `token_*.json` e `consentimento.json`.

## Configuração

Fuso horário (`America/Sao_Paulo`), horários padrão de acordar e dormir (6h e 22h, substituídos pelo perfil da conta), duração mínima padrão de um horário livre (30 min, substituída pela hora livre da conta), reserva livre por dia (2 h), comportamento de eventos de dia inteiro e parâmetros do RAG ficam em `destrava/core/config.py`. O que muda de máquina para máquina (servidor de IA, modelos, tempos limite e chave) vem das [variáveis de ambiente](#variáveis-de-ambiente).

## Problemas comuns

| Mensagem ou sintoma | O que fazer |
|---|---|
| `ModuleNotFoundError: destrava` | Rode a partir da raiz do projeto e use `python -m scripts.<nome>` (com `-m`). |
| `ModuleNotFoundError: torch` ou `sentence_transformers` ao iniciar o backend | Você está no modo local sem as dependências pesadas. Instale `requirements-ia.txt` ou defina `STORY_POINTS_URL` (modo B). |
| `credentials.json` não encontrado | Siga [Credenciais do Google](#credenciais-do-google) e salve o arquivo na raiz do projeto. |
| O login abre o navegador na máquina errada | O OAuth abre o navegador de quem roda o backend. Rode o backend na sua própria máquina (o modo B só move a IA para o servidor). |
| Frontend mostra erro de rede / CORS | Confira se o backend está em `http://localhost:8000` e se `NEXT_PUBLIC_API_URL` em `frontend/.env.local` aponta para ele. Para outra origem, defina `CORS_ORIGINS`. |
| `SSL: CERTIFICATE_VERIFY_FAILED` ao falar com o Google | A rede pode estar interceptando a conexão (ex.: Wi-Fi com login). Tente outra rede. Não desative a verificação de certificado. |
| Erro de fuso horário no Windows (`ZoneInfo`) | `pip install tzdata` (já está no `requirements.txt`). |
| Autorização do Google travada ou com conta errada | Apague `token_readonly.json` (leitura) e/ou `token_calendar.json` (escrita) e rode de novo. |
| "Não foi possível conectar ao Ollama" | Modo A: abra o Ollama. Modo B: confira a Tailscale nos dois PCs, se o Ollama do servidor usa `OLLAMA_HOST=0.0.0.0:11434` e se a regra de firewall existe. |
| "O Ollama excedeu o tempo limite" | A GPU está atendendo outras pessoas. Aumente `TIMEOUT_LLM` (ex.: `600`) ou, no servidor, ajuste `OLLAMA_NUM_PARALLEL`. |
| Ollama retorna HTTP 404 | O modelo de `MODELO` (ou do seletor do chat) não foi baixado **onde o Ollama roda**: `ollama pull <modelo>` lá. |
| `503` "serviço de story points" no `POST /projetos` | O serviço da porta `8001` não está rodando, ou a Tailscale caiu. Teste com `curl http://<ip>:8001/saude`. |
| "recusou a chave de API" | `CHAVE_API_IA` da sua máquina é diferente da do servidor. |
| Plano com etapas estranhas ou cortado | Confira se `NUM_CTX` é `8192` e rode `python -m scripts.teste_corte`. |

## Documentação

| Documento | Assunto |
|---|---|
| [`docs/contrato.md`](docs/contrato.md) | Contrato JSON das ferramentas da agenda |
| [`docs/visualizar.md`](docs/visualizar.md), [`criar.md`](docs/criar.md), [`editar.md`](docs/editar.md), [`excluir.md`](docs/excluir.md) | Cada ferramenta da agenda |
| [`docs/supervisor.md`](docs/supervisor.md) | Supervisor: interpretação, prazo, encaixe Pomodoro e confirmação |
| [`docs/planejador.md`](docs/planejador.md) | Planejador e estimativa de story points |
| [`docs/api.md`](docs/api.md) | Rotas do backend e eventos do chat |
| [`docs/rag.md`](docs/rag.md) | RAG |
| [`frontend/README.md`](frontend/README.md) | Frontend |

## Licença

Ver [`LICENSE`](LICENSE).
