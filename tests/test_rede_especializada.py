"""Testes da rede neural especializada por usuário (sem baixar BGE-M3)."""

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import mlflow
import pytest
import torch
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.calendario as calendario
import backend.main as main
import backend.perfil as perfil
import backend.servidor_story_points as servidor
import backend.story_points as story_points
from backend.story_points import StoryPointsPredictor, StoryPointsRemoto, _criar_mlp
from destrava.core import config, pomodoro
from mlops import especializada
from tests.test_calendario_api import ServicoFalso


def _criar_checkpoint_global_sintetico(caminho: Path, emb_dim: int = 16, input_size: int = 8) -> dict:
    modelo = _criar_mlp(input_size)
    with torch.no_grad():
        for parametro in modelo.parameters():
            parametro.fill_(0.05)

    artefato = {
        "model_state_dict": modelo.state_dict(),
        "model_class": "MLP",
        "input_size": input_size,
        "embedding_model": "BAAI/bge-m3",
        "max_seq_len": 512,
        "max_chars": 4000,
        "pca_components": torch.eye(input_size, emb_dim, dtype=torch.float32),
        "pca_mean": torch.zeros(emb_dim, dtype=torch.float32),
        "scaler_mean": torch.zeros(input_size, dtype=torch.float32),
        "scaler_scale": torch.ones(input_size, dtype=torch.float32),
        "target_transform": "log1p",
        "prediction_transform": "expm1",
    }
    caminho.parent.mkdir(parents=True, exist_ok=True)
    torch.save(artefato, caminho)
    return artefato


def test_registrar_amostra_isola_por_usuario_e_evita_duplicata(tmp_path):
    dir_datasets = tmp_path / "datasets"
    dir_modelos = tmp_path / "modelos"

    m1 = especializada.registrar_amostra_usuario(
        email="Ana@Exemplo.com",
        texto="Criar endpoint de login",
        story_points=5,
        projeto_id="proj-1",
        evento_id="ev-1",
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
    )
    # Mesmo event_id não deve duplicar
    m2 = especializada.registrar_amostra_usuario(
        email="ana@exemplo.com",
        texto="Criar endpoint de login",
        story_points=5,
        projeto_id="proj-1",
        evento_id="ev-1",
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
    )
    # Outro usuário fica em pasta separada
    m_outro = especializada.registrar_amostra_usuario(
        email="bruno@exemplo.com",
        texto="Configurar banco",
        story_points=3,
        projeto_id="proj-2",
        evento_id="ev-2",
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
    )

    assert m1["total_amostras"] == 1
    assert m2["total_amostras"] == 1
    assert m2["total_projetos"] == 1
    assert m_outro["total_amostras"] == 1

    dataset_ana, _, _ = especializada.caminhos_usuario("ana@exemplo.com", dir_datasets, dir_modelos)
    with dataset_ana.open("r", encoding="utf-8", newline="") as f:
        linhas = list(csv.DictReader(f))
    assert len(linhas) == 1
    assert linhas[0]["storypoints"] == "5"


def test_gatilho_automatico_por_projetos_e_fine_tuning(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    uri_mlflow = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri_mlflow)
    dir_datasets = tmp_path / "datasets"
    dir_modelos = tmp_path / "modelos"
    modelo_global = tmp_path / "global" / "rede_neural.pt"
    global_artefato = _criar_checkpoint_global_sintetico(modelo_global, emb_dim=16, input_size=8)

    def fake_encode(textos):
        return torch.ones((len(textos), 16), dtype=torch.float32) * 0.5

    # Projeto 1: ainda abaixo do mínimo (1 projeto, 1 amostra)
    r1 = especializada.registrar_e_atualizar_modelo_usuario(
        email="dev@destrava.ai",
        texto="Planejar arquitetura",
        story_points=3,
        projeto_id="proj-1",
        evento_id="ev-1",
        sincrono=True,
        modelo_global_path=modelo_global,
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
        encode_fn=fake_encode,
    )
    assert r1["treino_disparado"] is False
    assert especializada.caminho_modelo_usuario("dev@destrava.ai", dir_modelos) is None

    # Projeto 2: atinge >= 2 projetos e dispara fine-tuning automático
    r2 = especializada.registrar_e_atualizar_modelo_usuario(
        email="dev@destrava.ai",
        texto="Implementar API REST",
        story_points=8,
        projeto_id="proj-2",
        evento_id="ev-2",
        sincrono=True,
        modelo_global_path=modelo_global,
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
        encode_fn=fake_encode,
    )
    assert r2["treino_disparado"] is True
    modelo_usuario = especializada.caminho_modelo_usuario("dev@destrava.ai", dir_modelos)
    assert modelo_usuario is not None and modelo_usuario.is_file()

    # Verifica que os pesos foram adaptados e o modelo global permaneceu intacto
    artefato_usuario = torch.load(modelo_usuario, map_location="cpu", weights_only=True)
    assert artefato_usuario["num_projects"] == 2
    assert artefato_usuario["num_samples"] == 2
    peso_global = global_artefato["model_state_dict"]["network.0.weight"]
    peso_usuario = artefato_usuario["model_state_dict"]["network.0.weight"]
    assert not torch.equal(peso_global, peso_usuario)

    # Nova tarefa no mesmo projeto (ainda < intervalo de 5 amostras): não retreina
    r3 = especializada.registrar_e_atualizar_modelo_usuario(
        email="dev@destrava.ai",
        texto="Escrever testes",
        story_points=2,
        projeto_id="proj-2",
        evento_id="ev-3",
        sincrono=True,
        modelo_global_path=modelo_global,
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
        encode_fn=fake_encode,
    )
    assert r3["treino_disparado"] is False

    # Novo projeto (proj-3): dispara retreinamento automático
    r4 = especializada.registrar_e_atualizar_modelo_usuario(
        email="dev@destrava.ai",
        texto="Deploy em produção",
        story_points=5,
        projeto_id="proj-3",
        evento_id="ev-4",
        sincrono=True,
        modelo_global_path=modelo_global,
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
        encode_fn=fake_encode,
    )
    assert r4["treino_disparado"] is True
    status = especializada.obter_status_usuario("dev@destrava.ai", dir_datasets, dir_modelos)
    assert status["modelo_disponivel"] is True
    assert status["total_projetos"] == 3
    assert status["amostras_ultimo_treino"] == 4
    tracker = mlflow.tracking.MlflowClient(tracking_uri=uri_mlflow)
    experimento = tracker.get_experiment_by_name("treino-especializado")
    runs = tracker.search_runs([experimento.experiment_id])
    assert len(runs) == 2
    assert len(tracker.get_metric_history(runs[0].info.run_id, "erro_treino")) == 12
    assert {
        "rede_global_mae_sp",
        "rede_global_rmse_sp",
        "rede_global_mdae_sp",
        "rede_global_msle",
        "rede_global_r2",
        "rede_especializada_mae_sp",
        "rede_especializada_rmse_sp",
        "rede_especializada_mdae_sp",
        "rede_especializada_msle",
        "rede_especializada_r2",
    } <= runs[0].data.metrics.keys()
    arquivos = tracker.list_artifacts(runs[0].info.run_id, "modelo")
    assert any(arquivo.path.endswith("rede_neural.pt") for arquivo in arquivos)


def test_predictor_local_usa_modelo_especializado_com_fallback_global(tmp_path, monkeypatch):
    modelo_global = tmp_path / "global" / "rede_neural.pt"
    dir_modelos = tmp_path / "modelos"
    _criar_checkpoint_global_sintetico(modelo_global, emb_dim=16, input_size=8)

    class EncoderFalso:
        def __init__(self, *args, **kwargs):
            self.max_seq_length = 512
            self.device = "cpu"

        def encode(self, textos, convert_to_tensor=True, normalize_embeddings=True):
            return torch.ones((len(textos), 16), dtype=torch.float32)

    import sentence_transformers
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", EncoderFalso)

    predictor = StoryPointsPredictor(
        model_path=modelo_global,
        dir_modelos_usuarios=dir_modelos,
    )
    tarefa = {
        "titulo": "Criar tela",
        "objetivo": "Tela de perfil",
        "entregaveis": "Componente React",
        "demonstracao": "Usuário edita perfil",
    }

    # Sem modelo especializado -> usa o global
    pred_global = predictor.prever(tarefa, usuario="maria@destrava.ai")

    # Cria modelo especializado para Maria que prevê ~13 story points (expm1(log1p(13)))
    uid = especializada.id_usuario("maria@destrava.ai")
    caminho_maria = dir_modelos / uid / "rede_neural.pt"
    artefato_maria = _criar_checkpoint_global_sintetico(caminho_maria, emb_dim=16, input_size=8)
    modelo_maria = _criar_mlp(8)
    with torch.no_grad():
        for p in modelo_maria.parameters():
            p.zero_()
        # Última camada: bias = log1p(13)
        modelo_maria.network[-1].bias.fill_(float(torch.log1p(torch.tensor(13.0))))
    artefato_maria["model_state_dict"] = modelo_maria.state_dict()
    torch.save(artefato_maria, caminho_maria)

    pred_maria = predictor.prever(tarefa, usuario="maria@destrava.ai")
    pred_outro = predictor.prever(tarefa, usuario="joao@destrava.ai")

    assert pred_maria == 13
    assert pred_outro == pred_global


def test_remoto_e_servidor_repassam_usuario(monkeypatch):
    recebidos = []

    class PredictorFalso:
        dispositivo = "cpu"

        def prever_lote(self, tarefas, usuario=None):
            recebidos.append((len(tarefas), usuario))
            return [8 if usuario == "vip@destrava.ai" else 3 for _ in tarefas]

    monkeypatch.setattr(servidor, "criar_predictor", PredictorFalso)

    with TestClient(servidor.app) as client:
        def enviar_para_asgi(request: httpx.Request) -> httpx.Response:
            resp = client.request(
                request.method,
                request.url.path,
                content=request.content,
                headers=dict(request.headers),
            )
            return httpx.Response(resp.status_code, content=resp.content, headers=resp.headers)

        remoto = StoryPointsRemoto(
            "http://servidor-ia",
            transport=httpx.MockTransport(enviar_para_asgi),
        )
        tarefa = {
            "titulo": "API",
            "objetivo": "Criar rota",
            "entregaveis": "Endpoint",
            "demonstracao": "Teste ok",
        }
        assert remoto.prever(tarefa, usuario="vip@destrava.ai") == 8
        assert remoto.prever(tarefa) == 3
        assert recebidos == [(1, "vip@destrava.ai"), (1, None)]


def test_concluir_tarefa_coleta_story_points_reais_para_usuario(tmp_path, monkeypatch):
    dir_datasets = tmp_path / "datasets"
    dir_modelos = tmp_path / "modelos"
    servico = ServicoFalso()

    dia = (datetime.now(config.FUSO) + timedelta(days=1)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    servico.banco["ev-10"] = {
        "id": "ev-10",
        "summary": "[Destrava] Implementar autenticação",
        "description": "Etapa 1\nObjetivo: Proteger rotas com JWT",
        "start": {"dateTime": dia.isoformat()},
        "end": {"dateTime": (dia + timedelta(hours=1)).isoformat()},
        "extendedProperties": {"private": {"meta": "projeto-abc"}},
    }

    monkeypatch.setattr(calendario, "get_service", lambda escopos: servico)
    monkeypatch.setattr(calendario, "buscar_storypoints_evento", lambda _id: 2)
    monkeypatch.setattr(calendario, "buscar_contexto_evento", lambda _id: None)
    monkeypatch.setattr(perfil, "email_ativo", lambda: "aluno@destrava.ai")
    monkeypatch.setattr(pomodoro, "MINUTOS_POR_STORY_POINT", 60)

    chamadas = []

    def registrar_fake(**kwargs):
        chamadas.append(kwargs)
        return especializada.registrar_amostra_usuario(
            email=kwargs["email"],
            texto=kwargs["texto"],
            story_points=kwargs["story_points"],
            projeto_id=kwargs["projeto_id"],
            evento_id=kwargs["evento_id"],
            dir_datasets=dir_datasets,
            dir_modelos=dir_modelos,
        )

    monkeypatch.setattr(calendario, "registrar_e_atualizar_modelo_usuario", registrar_fake)

    app = FastAPI()
    app.include_router(calendario.router)
    cliente = TestClient(app)

    resp = cliente.post("/calendar/events/ev-10/concluir", json={"tempo_gasto_minutos": 180})
    assert resp.status_code == 200
    assert len(chamadas) == 1
    # 180 minutos / 60 min por SP = 3 story points reais
    assert chamadas[0]["story_points"] == 3
    assert chamadas[0]["projeto_id"] == "projeto-abc"
    assert chamadas[0]["email"] == "aluno@destrava.ai"

    status = especializada.obter_status_usuario("aluno@destrava.ai", dir_datasets, dir_modelos)
    assert status["total_amostras"] == 1
    assert status["total_projetos"] == 1
