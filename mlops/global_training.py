"""Treinamento da rede neural global para estimativa de story points.

Mantém um dataset global (mlops/global_dataset.csv) com metadados associados
(mlops/global_metadata.json) e um modelo treinado (modelos/rede_neural.pt).

Fluxo manual:
1. O dataset global é atualizado via `registrar_amostra_global` (ex.: tarefas editadas).
2. O treinamento do modelo é disparado MANUALMENTE via `treinar_modelo_global()`
   quando o usuário desejar (ex.: via script, CLI ou endpoint administrativo).
3. O treino usa BGE-M3 + PCA + StandardScaler + MLP, salvando todos os parâmetros
   necessários para inferência no checkpoint.
4. Não há retreinamento automático — o usuário decide quando treinar.
"""

from __future__ import annotations

import csv
import json
import os
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import torch
from sentence_transformers import SentenceTransformer
from sklearn.decomposition import PCA
from sklearn.preprocessing import StandardScaler
from torch.utils.data import DataLoader, TensorDataset

RAIZ_PROJETO = Path(__file__).resolve().parents[1]
DATASET_GLOBAL_PATH = RAIZ_PROJETO / "mlops" / "global_dataset.csv"
METADATA_GLOBAL_PATH = RAIZ_PROJETO / "mlops" / "global_metadata.json"
MODELO_GLOBAL_PATH = RAIZ_PROJETO / "modelos" / "rede_neural.pt"
EMBEDDING_CACHE_PATH = RAIZ_PROJETO / "mlops" / "embeddings_cache.npz"

# Critérios de retreinamento automático.
MIN_AMOSTRAS_GLOBAL = 50          # mínimo de amostras para primeiro treino
INTERVALO_RETREINO_AMOSTRAS = 100  # retreinar a cada N novas amostras

# Hiperparâmetros de treino (configuração fixa, sem busca).
EPOCHS_GLOBAL = 16
BATCH_SIZE_GLOBAL = 256
LR_GLOBAL = 1e-3
WEIGHT_DECAY_GLOBAL = 1e-4
DROPOUT_GLOBAL = 0.1
PCA_DIMS = 64
MAX_STORY_POINTS = 30
MAX_CHARS = 4000
SEED = 42

# Embeddings
EMBEDDING_MODEL = "BAAI/bge-m3"
MAX_SEQ_LEN = 512
ENCODE_BATCH = 32

COLUNAS_DATASET = ("text", "storypoints", "created_at")

_LOCK_GLOBAL = threading.Lock()
_LOCK_TREINO_GLOBAL = threading.Lock()


def _ler_metadata(metadata_path: Path = METADATA_GLOBAL_PATH) -> dict[str, Any]:
    if metadata_path.is_file():
        try:
            dados = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                return dados
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "total_amostras": 0,
        "amostras_ultimo_treino": 0,
        "modelo_ativo": False,
        "ultimo_treino_em": None,
        "atualizado_em": None,
        "embedding_model": EMBEDDING_MODEL,
        "max_seq_len": MAX_SEQ_LEN,
        "max_chars": MAX_CHARS,
        "pca_dims": PCA_DIMS,
        "epochs": EPOCHS_GLOBAL,
        "batch_size": BATCH_SIZE_GLOBAL,
        "lr": LR_GLOBAL,
        "weight_decay": WEIGHT_DECAY_GLOBAL,
        "dropout": DROPOUT_GLOBAL,
    }


def _salvar_json_atomico(caminho: Path, dados: dict[str, Any]) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temporario = caminho.with_suffix(caminho.suffix + ".tmp")
    temporario.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporario, caminho)


def _ler_linhas_dataset(dataset_path: Path) -> list[dict[str, str]]:
    if not dataset_path.is_file():
        return []
    with dataset_path.open("r", encoding="utf-8", newline="") as arquivo:
        leitor = csv.DictReader(arquivo)
        linhas = []
        for linha in leitor:
            texto = (linha.get("text") or "").strip()
            if not texto:
                continue
            # Garante que created_at existe (compatibilidade com formato antigo)
            if "created_at" not in linha:
                linha["created_at"] = ""
            linhas.append(linha)
        return linhas


def _escrever_dataset_completo(dataset_path: Path, linhas: list[dict[str, str]]) -> None:
    """Reescreve o dataset completo (para deduplicação/limpeza).

    Preserva o formato original (com ou sem created_at) para compatibilidade.
    """
    dataset_path.parent.mkdir(parents=True, exist_ok=True)

    # Detecta se o arquivo original tem created_at
    tem_created_at = False
    if dataset_path.is_file():
        with dataset_path.open("r", encoding="utf-8", newline="") as arquivo:
            leitor = csv.reader(arquivo)
            cabecalho = next(leitor, None)
            if cabecalho and "created_at" in cabecalho:
                tem_created_at = True

    fieldnames = COLUNAS_DATASET if tem_created_at else ("text", "storypoints")

    temporario = dataset_path.with_suffix(dataset_path.suffix + ".tmp")
    with temporario.open("w", encoding="utf-8", newline="") as arquivo:
        escritor = csv.DictWriter(arquivo, fieldnames=fieldnames)
        escritor.writeheader()
        for linha in linhas:
            # Remove created_at se o formato original não tiver
            if not tem_created_at:
                linha_escrever = {k: v for k, v in linha.items() if k != "created_at"}
            else:
                linha_escrever = linha
            escritor.writerow(linha_escrever)
    os.replace(temporario, dataset_path)


def _ajustar_embeddings(textos: list[str], usar_cache: bool = True) -> np.ndarray:
    """Gera ou carrega embeddings do BGE-M3 com cache em NPZ."""
    keys = np.array(textos)

    if usar_cache and EMBEDDING_CACHE_PATH.is_file():
        try:
            cached = np.load(EMBEDDING_CACHE_PATH, allow_pickle=True)
            cache_matches = (
                str(cached.get("encoder", "")) == EMBEDDING_MODEL
                and int(cached.get("max_len", -1)) == MAX_SEQ_LEN
                and int(cached.get("max_chars", -1)) == MAX_CHARS
                and np.array_equal(cached.get("keys", np.array([], dtype=object)), keys)
            )
            if cache_matches:
                print("Embeddings globais carregados do cache.")
                return cached["emb"].astype(np.float32)
        except (OSError, KeyError, ValueError):
            pass

    print("Gerando embeddings globais...")
    encoder = SentenceTransformer(EMBEDDING_MODEL)
    encoder.max_seq_length = MAX_SEQ_LEN
    textos_cortados = [t[:MAX_CHARS] for t in textos]
    embeddings = encoder.encode(
        textos_cortados,
        batch_size=ENCODE_BATCH,
        normalize_embeddings=True,
        show_progress_bar=True,
        convert_to_numpy=True,
    ).astype(np.float32)

    if usar_cache:
        EMBEDDING_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        np.savez(
            EMBEDDING_CACHE_PATH,
            emb=embeddings,
            keys=keys,
            encoder=EMBEDDING_MODEL,
            max_len=MAX_SEQ_LEN,
            max_chars=MAX_CHARS,
        )

    return embeddings


def _fit_preprocessamento(embeddings: np.ndarray, n_components: int = PCA_DIMS):
    """Ajusta PCA e StandardScaler nos embeddings."""
    n_components = min(n_components, embeddings.shape[1], len(embeddings) - 1)
    if n_components < 1:
        raise ValueError("Amostras insuficientes para ajustar o PCA.")

    pca = PCA(n_components=n_components, random_state=SEED)
    reduzidos = pca.fit_transform(embeddings)
    scaler = StandardScaler().fit(reduzidos)
    features = scaler.transform(reduzidos).astype(np.float32)

    return features, pca, scaler


def _criar_mlp(input_size: int, dropout: float = DROPOUT_GLOBAL) -> torch.nn.Module:
    """Cria a MLP com a arquitetura fixa do treino global."""
    class MLPGlobal(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.network = torch.nn.Sequential(
                torch.nn.Linear(input_size, 64),
                torch.nn.ReLU(),
                torch.nn.Dropout(dropout),
                torch.nn.Linear(64, 32),
                torch.nn.ReLU(),
                torch.nn.Linear(32, 16),
                torch.nn.ReLU(),
                torch.nn.Linear(16, 1),
            )

        def forward(self, features: torch.Tensor) -> torch.Tensor:
            return self.network(features)

    return MLPGlobal()


def _treinar_mlp(
    features: np.ndarray,
    targets: np.ndarray,
    input_size: int,
    epochs: int = EPOCHS_GLOBAL,
    lr: float = LR_GLOBAL,
    weight_decay: float = WEIGHT_DECAY_GLOBAL,
    dropout: float = DROPOUT_GLOBAL,
    batch_size: int = BATCH_SIZE_GLOBAL,
    on_epoch: Callable[[int, float], None] | None = None,
) -> torch.nn.Module:
    """Treina a MLP global por número fixo de épocas."""
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    model = _criar_mlp(input_size, dropout).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
    loss_fn = torch.nn.SmoothL1Loss(beta=0.5)

    y_log = torch.log1p(torch.tensor(targets, dtype=torch.float32).reshape(-1, 1))
    dataset = TensorDataset(torch.tensor(features, dtype=torch.float32), y_log)
    loader = DataLoader(dataset, batch_size=min(batch_size, len(dataset)), shuffle=True)

    # Seed fixo para reprodutibilidade
    torch.manual_seed(SEED)
    np.random.seed(SEED)

    model.train()
    for epoca in range(max(1, epochs)):
        erro_total = 0.0
        for batch_x, batch_y in loader:
            batch_x = batch_x.to(device)
            batch_y = batch_y.to(device)
            optimizer.zero_grad()
            loss = loss_fn(model(batch_x), batch_y)
            loss.backward()
            optimizer.step()
            erro_total += loss.item() * len(batch_x)
        if on_epoch is not None:
            on_epoch(epoca + 1, erro_total / len(dataset))

    model.eval()
    return model.to("cpu")


def registrar_amostra_global(
    texto: str,
    story_points: int,
    dataset_path: Path = DATASET_GLOBAL_PATH,
    metadata_path: Path = METADATA_GLOBAL_PATH,
) -> dict[str, Any]:
    """Registra uma nova amostra no dataset global.

    Evita duplicatas exatas pelo texto.
    """
    texto_limpo = (texto or "").strip()
    if not texto_limpo:
        raise ValueError("O texto da tarefa não pode ser vazio.")
    if not isinstance(story_points, int) or isinstance(story_points, bool):
        raise ValueError("story_points deve ser um inteiro.")
    sp_limitado = max(1, min(MAX_STORY_POINTS, story_points))

    with _LOCK_GLOBAL:
        linhas_existentes = _ler_linhas_dataset(dataset_path)

        # Verifica duplicata exata
        if any((l.get("text") or "").strip() == texto_limpo for l in linhas_existentes):
            metadata = _ler_metadata(metadata_path)
            metadata["modelo_ativo"] = MODELO_GLOBAL_PATH.is_file()
            return metadata

        agora_iso = datetime.now(timezone.utc).isoformat()
        nova_linha = {
            "text": texto_limpo,
            "storypoints": str(sp_limitado),
            "created_at": agora_iso,
        }
        linhas_existentes.append(nova_linha)

        _escrever_dataset_completo(dataset_path, linhas_existentes)

        metadata = _ler_metadata(metadata_path)
        metadata["total_amostras"] = len(linhas_existentes)
        metadata["modelo_ativo"] = MODELO_GLOBAL_PATH.is_file()
        metadata["atualizado_em"] = agora_iso
        _salvar_json_atomico(metadata_path, metadata)

        return metadata


def obter_status_global(
    dataset_path: Path = DATASET_GLOBAL_PATH,
    metadata_path: Path = METADATA_GLOBAL_PATH,
    modelo_path: Path = MODELO_GLOBAL_PATH,
) -> dict[str, Any]:
    """Retorna métricas e status do modelo global."""
    metadata = _ler_metadata(metadata_path)
    total_amostras = int(metadata.get("total_amostras") or 0)
    modelo_disponivel = modelo_path.is_file()

    return {
        "total_amostras": total_amostras,
        "modelo_disponivel": modelo_disponivel,
        "atingiu_minimo": total_amostras >= MIN_AMOSTRAS_GLOBAL,
        "treino_manual": True,  # Indica que o treino é manual
        "amostras_ultimo_treino": int(metadata.get("amostras_ultimo_treino") or 0),
        "novas_amostras_desde_treino": total_amostras - int(metadata.get("amostras_ultimo_treino") or 0),
        "ultimo_treino_em": metadata.get("ultimo_treino_em"),
        "caminho_dataset": str(dataset_path),
        "caminho_modelo": str(modelo_path),
        "config": {
            "embedding_model": metadata.get("embedding_model", EMBEDDING_MODEL),
            "max_seq_len": metadata.get("max_seq_len", MAX_SEQ_LEN),
            "max_chars": metadata.get("max_chars", MAX_CHARS),
            "pca_dims": metadata.get("pca_dims", PCA_DIMS),
            "epochs": metadata.get("epochs", EPOCHS_GLOBAL),
            "batch_size": metadata.get("batch_size", BATCH_SIZE_GLOBAL),
            "lr": metadata.get("lr", LR_GLOBAL),
            "weight_decay": metadata.get("weight_decay", WEIGHT_DECAY_GLOBAL),
            "dropout": metadata.get("dropout", DROPOUT_GLOBAL),
        },
    }


def treinar_modelo_global(
    dataset_path: Path = DATASET_GLOBAL_PATH,
    metadata_path: Path = METADATA_GLOBAL_PATH,
    modelo_path: Path = MODELO_GLOBAL_PATH,
    epochs: int = EPOCHS_GLOBAL,
    lr: float = LR_GLOBAL,
    weight_decay: float = WEIGHT_DECAY_GLOBAL,
    dropout: float = DROPOUT_GLOBAL,
    batch_size: int = BATCH_SIZE_GLOBAL,
    pca_dims: int = PCA_DIMS,
    usar_cache_embeddings: bool = True,
) -> Path:
    """Executa treino completo do modelo global com todos os dados disponíveis."""
    if not dataset_path.is_file():
        raise FileNotFoundError(f"Dataset global não encontrado em: {dataset_path}")

    with _LOCK_TREINO_GLOBAL:
        with _LOCK_GLOBAL:
            linhas = _ler_linhas_dataset(dataset_path)
            metadata = _ler_metadata(metadata_path)

        textos: list[str] = []
        targets: list[float] = []
        for linha in linhas:
            texto = (linha.get("text") or "").strip()
            try:
                sp = float(linha.get("storypoints") or 0)
            except ValueError:
                continue
            if texto and 0 < sp <= MAX_STORY_POINTS:
                textos.append(texto)
                targets.append(sp)

        if not textos:
            raise ValueError("Sem amostras válidas no dataset global.")

        if len(textos) < MIN_AMOSTRAS_GLOBAL:
            raise ValueError(f"Mínimo de {MIN_AMOSTRAS_GLOBAL} amostras necessário para treino global.")

        from mlops.tracking import calcular_metricas_story_points, configurar_mlflow

        mlflow = configurar_mlflow("treino-global")
        with mlflow.start_run(run_name="rede-global"):
            mlflow.set_tag("avaliacao", "in-sample")
            mlflow.log_params({
                "epochs": max(1, epochs),
                "lr": lr,
                "weight_decay": weight_decay,
                "dropout": dropout,
                "batch_size": batch_size,
                "pca_dims_configurada": pca_dims,
                "amostras": len(textos),
                "embedding_model": EMBEDDING_MODEL,
            })
            print(f"Treinando modelo global com {len(textos)} amostras...")

            embeddings = _ajustar_embeddings(textos, usar_cache=usar_cache_embeddings)
            features, pca, scaler = _fit_preprocessamento(embeddings, n_components=pca_dims)

            input_size = features.shape[1]
            mlflow.log_param("pca_dims", input_size)
            model = _treinar_mlp(
                features=features,
                targets=np.array(targets, dtype=np.float32),
                input_size=input_size,
                epochs=epochs,
                lr=lr,
                weight_decay=weight_decay,
                dropout=dropout,
                batch_size=batch_size,
                on_epoch=lambda epoca, erro: mlflow.log_metric(
                    "erro_treino", erro, step=epoca
                ),
            )
            with torch.inference_mode():
                previsoes = torch.expm1(
                    model(torch.tensor(features, dtype=torch.float32))
                ).numpy().reshape(-1)
            mlflow.log_metrics(
                calcular_metricas_story_points(targets, previsoes, prefixo="treino_")
            )

            checkpoint = {
                "model_state_dict": {
                    nome: tensor.detach().cpu() for nome, tensor in model.state_dict().items()
                },
                "model_class": "MLP",
                "input_size": input_size,
                "embedding_model": EMBEDDING_MODEL,
                "max_seq_len": MAX_SEQ_LEN,
                "max_chars": MAX_CHARS,
                "pca_components": torch.tensor(pca.components_, dtype=torch.float32),
                "pca_mean": torch.tensor(pca.mean_, dtype=torch.float32),
                "scaler_mean": torch.tensor(scaler.mean_, dtype=torch.float32),
                "scaler_scale": torch.tensor(scaler.scale_, dtype=torch.float32),
                "target_transform": "log1p",
                "prediction_transform": "expm1",
                "num_samples": len(textos),
                "trained_at": datetime.now(timezone.utc).isoformat(),
                "config": {
                    "pca_dims": pca_dims,
                    "epochs": epochs,
                    "lr": lr,
                    "weight_decay": weight_decay,
                    "dropout": dropout,
                    "batch_size": batch_size,
                },
            }

            modelo_path.parent.mkdir(parents=True, exist_ok=True)
            temporario = modelo_path.with_suffix(".pt.tmp")
            torch.save(checkpoint, temporario)
            os.replace(temporario, modelo_path)
            mlflow.log_artifact(str(modelo_path), artifact_path="modelo")

            with _LOCK_GLOBAL:
                metadata_atual = _ler_metadata(metadata_path)
                metadata_atual["amostras_ultimo_treino"] = len(textos)
                metadata_atual["modelo_ativo"] = True
                metadata_atual["ultimo_treino_em"] = datetime.now(timezone.utc).isoformat()
                metadata_atual.update({
                    "embedding_model": EMBEDDING_MODEL,
                    "max_seq_len": MAX_SEQ_LEN,
                    "max_chars": MAX_CHARS,
                    "pca_dims": pca_dims,
                    "epochs": epochs,
                    "batch_size": batch_size,
                    "lr": lr,
                    "weight_decay": weight_decay,
                    "dropout": dropout,
                })
                _salvar_json_atomico(metadata_path, metadata_atual)

            print(f"Modelo global salvo em: {modelo_path}")
            print(f"Amostras: {len(textos)} | PCA: {input_size} componentes")
            return modelo_path


def registrar_e_atualizar_global(
    texto: str,
    story_points: int,
    *,
    dataset_path: Path = DATASET_GLOBAL_PATH,
    metadata_path: Path = METADATA_GLOBAL_PATH,
) -> dict[str, Any]:
    """Registra a amostra no dataset global.

    O treinamento do modelo NÃO é disparado automaticamente.
    Use `treinar_modelo_global()` manualmente quando desejar treinar/retrainar.
    """
    metadata = registrar_amostra_global(
        texto=texto,
        story_points=story_points,
        dataset_path=dataset_path,
        metadata_path=metadata_path,
    )
    return {**metadata, "treino_disparado": False}