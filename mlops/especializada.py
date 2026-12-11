"""Rede neural especializada por usuário para estimativa de story points.

Mantém um dataset individual (mlops/usuarios/<user_id>/dataset.csv) e um modelo
fine-tuned por usuário (modelos/usuarios/<user_id>/rede_neural.pt) a partir do
modelo global (modelos/rede_neural.pt), sem alterar o dataset ou o treino global.

Fluxo automático:
1. Ao concluir uma tarefa no calendário, o tempo real gasto é convertido em
   story points usando a calibração do usuário e registrado no dataset dele.
2. Quando o usuário atinge o mínimo configurado (projetos ou amostras), a MLP
   global passa por fine-tuning com os dados do usuário mantendo o mesmo BGE-M3,
   PCA e StandardScaler.
3. A cada novo projeto concluído ou novo lote de amostras, o modelo do usuário
   é retreinado automaticamente.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import threading
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

RAIZ_PROJETO = Path(__file__).resolve().parents[1]
DIR_DATASETS_USUARIOS = RAIZ_PROJETO / "mlops" / "usuarios"
DIR_MODELOS_USUARIOS = RAIZ_PROJETO / "modelos" / "usuarios"
MODELO_GLOBAL_PATH = RAIZ_PROJETO / "modelos" / "rede_neural.pt"

# Critérios de ativação e retreinamento automático.
MIN_PROJETOS_ESPECIALIZADA = 2
MIN_AMOSTRAS_ESPECIALIZADA = 10
INTERVALO_RETREINO_AMOSTRAS = 5

# Hiperparâmetros de fine-tuning (conservadores para evitar catastrophic forgetting).
EPOCHS_FINETUNING = 12
BATCH_SIZE_FINETUNING = 32
LR_FINETUNING = 5e-4
WEIGHT_DECAY_FINETUNING = 1e-4
MAX_STORY_POINTS = 30

COLUNAS_DATASET = ("text", "storypoints", "project_id", "event_id", "created_at")

_LOCKS_POR_USUARIO: dict[str, threading.Lock] = {}
_LOCKS_TREINO_POR_USUARIO: dict[str, threading.Lock] = {}
_LOCK_GERAL = threading.Lock()


def _lock_usuario(user_id: str) -> threading.Lock:
    with _LOCK_GERAL:
        return _LOCKS_POR_USUARIO.setdefault(user_id, threading.Lock())


def _lock_treino_usuario(user_id: str) -> threading.Lock:
    with _LOCK_GERAL:
        return _LOCKS_TREINO_POR_USUARIO.setdefault(user_id, threading.Lock())


def id_usuario(email: str) -> str:
    """Identificador estável e seguro para sistema de arquivos a partir do e-mail."""
    normalizado = (email or "").strip().lower()
    if not normalizado:
        raise ValueError("O e-mail do usuário não pode ser vazio.")
    prefixo = re.sub(r"[^a-z0-9]+", "_", normalizado.split("@")[0]).strip("_")[:24] or "user"
    digest = hashlib.sha256(normalizado.encode("utf-8")).hexdigest()[:12]
    return f"{prefixo}_{digest}"


def caminhos_usuario(
    email: str,
    dir_datasets: Path = DIR_DATASETS_USUARIOS,
    dir_modelos: Path = DIR_MODELOS_USUARIOS,
) -> tuple[Path, Path, Path]:
    """Retorna (dataset_csv, metadata_json, modelo_pt) para o usuário."""
    uid = id_usuario(email)
    pasta_dados = dir_datasets / uid
    pasta_modelo = dir_modelos / uid
    return (
        pasta_dados / "dataset.csv",
        pasta_dados / "metadata.json",
        pasta_modelo / "rede_neural.pt",
    )


def caminho_modelo_usuario(
    email: str,
    dir_modelos: Path = DIR_MODELOS_USUARIOS,
) -> Path | None:
    """Retorna o caminho do modelo especializado se ele existir; senão, None."""
    if not (email or "").strip():
        return None
    uid = id_usuario(email)
    modelo = dir_modelos / uid / "rede_neural.pt"
    return modelo if modelo.is_file() else None


def _ler_metadata(metadata_path: Path, email: str) -> dict[str, Any]:
    if metadata_path.is_file():
        try:
            dados = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(dados, dict):
                return dados
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "email": email.strip().lower(),
        "user_id": id_usuario(email),
        "projetos": [],
        "total_projetos": 0,
        "total_amostras": 0,
        "amostras_ultimo_treino": 0,
        "projetos_ultimo_treino": 0,
        "modelo_ativo": False,
        "ultimo_treino_em": None,
        "atualizado_em": None,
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
        return [linha for linha in leitor if (linha.get("text") or "").strip()]


def deve_retreinar(
    metadata: dict[str, Any],
    modelo_path: Path,
    min_projetos: int = MIN_PROJETOS_ESPECIALIZADA,
    min_amostras: int = MIN_AMOSTRAS_ESPECIALIZADA,
    intervalo_amostras: int = INTERVALO_RETREINO_AMOSTRAS,
) -> bool:
    """Define se o modelo especializado deve ser criado ou retreinado agora."""
    total_projetos = int(metadata.get("total_projetos") or 0)
    total_amostras = int(metadata.get("total_amostras") or 0)

    atingiu_minimo = total_projetos >= min_projetos or total_amostras >= min_amostras
    if not atingiu_minimo or total_amostras <= 0:
        return False

    if not modelo_path.is_file():
        return True

    projetos_ultimo = int(metadata.get("projetos_ultimo_treino") or 0)
    amostras_ultimo = int(metadata.get("amostras_ultimo_treino") or 0)
    if total_projetos > projetos_ultimo:
        return True
    if (total_amostras - amostras_ultimo) >= intervalo_amostras:
        return True
    return False


def registrar_amostra_usuario(
    email: str,
    texto: str,
    story_points: int,
    projeto_id: str | None = None,
    evento_id: str | None = None,
    dir_datasets: Path = DIR_DATASETS_USUARIOS,
    dir_modelos: Path = DIR_MODELOS_USUARIOS,
) -> dict[str, Any]:
    """Registra uma tarefa concluída no dataset individual do usuário.

    Evita duplicatas pelo ``evento_id`` quando informado.
    """
    texto_limpo = (texto or "").strip()
    if not texto_limpo:
        raise ValueError("O texto da tarefa não pode ser vazio.")
    if not isinstance(story_points, int) or isinstance(story_points, bool):
        raise ValueError("story_points deve ser um inteiro.")
    sp_limitado = max(1, min(MAX_STORY_POINTS, story_points))

    uid = id_usuario(email)
    dataset_path, metadata_path, modelo_path = caminhos_usuario(email, dir_datasets, dir_modelos)
    projeto_limpo = (projeto_id or "").strip()
    evento_limpo = (evento_id or "").strip()

    with _lock_usuario(uid):
        linhas_existentes = _ler_linhas_dataset(dataset_path)
        if evento_limpo and any((l.get("event_id") or "") == evento_limpo for l in linhas_existentes):
            metadata = _ler_metadata(metadata_path, email)
            metadata["modelo_ativo"] = modelo_path.is_file()
            return metadata

        dataset_path.parent.mkdir(parents=True, exist_ok=True)
        novo_arquivo = not dataset_path.is_file() or dataset_path.stat().st_size == 0
        agora_iso = datetime.now(timezone.utc).isoformat()
        with dataset_path.open("a", encoding="utf-8", newline="") as arquivo:
            escritor = csv.writer(arquivo)
            if novo_arquivo:
                escritor.writerow(COLUNAS_DATASET)
            escritor.writerow((texto_limpo, sp_limitado, projeto_limpo, evento_limpo, agora_iso))

        metadata = _ler_metadata(metadata_path, email)
        projetos = list(metadata.get("projetos") or [])
        if projeto_limpo and projeto_limpo not in projetos:
            projetos.append(projeto_limpo)
        metadata["projetos"] = projetos
        metadata["total_projetos"] = len(projetos)
        metadata["total_amostras"] = len(linhas_existentes) + 1
        metadata["modelo_ativo"] = modelo_path.is_file()
        metadata["atualizado_em"] = agora_iso
        _salvar_json_atomico(metadata_path, metadata)
        return metadata


def obter_status_usuario(
    email: str,
    dir_datasets: Path = DIR_DATASETS_USUARIOS,
    dir_modelos: Path = DIR_MODELOS_USUARIOS,
) -> dict[str, Any]:
    """Retorna métricas e status do modelo especializado do usuário."""
    dataset_path, metadata_path, modelo_path = caminhos_usuario(email, dir_datasets, dir_modelos)
    metadata = _ler_metadata(metadata_path, email)
    total_projetos = int(metadata.get("total_projetos") or 0)
    total_amostras = int(metadata.get("total_amostras") or 0)
    modelo_disponivel = modelo_path.is_file()
    return {
        "email": metadata["email"],
        "user_id": metadata["user_id"],
        "total_projetos": total_projetos,
        "total_amostras": total_amostras,
        "modelo_disponivel": modelo_disponivel,
        "atingiu_minimo": (
            total_projetos >= MIN_PROJETOS_ESPECIALIZADA
            or total_amostras >= MIN_AMOSTRAS_ESPECIALIZADA
        ),
        "precisa_retreinar": deve_retreinar(metadata, modelo_path),
        "amostras_ultimo_treino": int(metadata.get("amostras_ultimo_treino") or 0),
        "projetos_ultimo_treino": int(metadata.get("projetos_ultimo_treino") or 0),
        "ultimo_treino_em": metadata.get("ultimo_treino_em"),
        "caminho_dataset": str(dataset_path),
        "caminho_modelo": str(modelo_path),
    }


def _carregar_mlp_do_checkpoint(artifact: dict[str, Any]):
    import torch
    from backend.story_points import _criar_mlp

    input_size = artifact.get("input_size")
    if not isinstance(input_size, int) or input_size <= 0:
        raise ValueError("O checkpoint global deve informar um input_size positivo.")
    model = _criar_mlp(input_size)
    model.load_state_dict(artifact["model_state_dict"])
    return model


def treinar_modelo_usuario(
    email: str,
    modelo_global_path: Path = MODELO_GLOBAL_PATH,
    dir_datasets: Path = DIR_DATASETS_USUARIOS,
    dir_modelos: Path = DIR_MODELOS_USUARIOS,
    encode_fn: Callable[[Sequence[str]], Any] | None = None,
    epochs: int = EPOCHS_FINETUNING,
    lr: float = LR_FINETUNING,
    weight_decay: float = WEIGHT_DECAY_FINETUNING,
) -> Path:
    """Executa fine-tuning da MLP global com os dados coletados do usuário."""
    if not modelo_global_path.is_file():
        raise FileNotFoundError(f"Modelo global não encontrado em: {modelo_global_path}")

    uid = id_usuario(email)
    dataset_path, metadata_path, modelo_path = caminhos_usuario(email, dir_datasets, dir_modelos)

    with _lock_treino_usuario(uid):
        with _lock_usuario(uid):
            linhas = _ler_linhas_dataset(dataset_path)
            metadata = _ler_metadata(metadata_path, email)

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
            raise ValueError(f"Sem amostras válidas no dataset do usuário {uid}.")

        import torch
        from torch.utils.data import DataLoader, TensorDataset

        global_artifact = torch.load(modelo_global_path, map_location="cpu", weights_only=True)
        max_chars = int(global_artifact.get("max_chars", 4000))
        textos_cortados = [t[:max_chars] for t in textos]

        if encode_fn is not None:
            emb_raw = encode_fn(textos_cortados)
            embeddings = torch.as_tensor(emb_raw, dtype=torch.float32).to("cpu")
        else:
            from sentence_transformers import SentenceTransformer

            encoder_name = global_artifact.get("embedding_model", "BAAI/bge-m3")
            encoder = SentenceTransformer(encoder_name)
            max_seq_len = global_artifact.get("max_seq_len")
            if isinstance(max_seq_len, int) and max_seq_len > 0:
                encoder.max_seq_length = max_seq_len
            embeddings = encoder.encode(
                textos_cortados,
                convert_to_tensor=True,
                normalize_embeddings=True,
            ).to("cpu").float()

        pca_components = global_artifact["pca_components"].float()
        pca_mean = global_artifact["pca_mean"].float()
        scaler_mean = global_artifact["scaler_mean"].float()
        scaler_scale = global_artifact["scaler_scale"].float()

        with torch.no_grad():
            reduced = (embeddings - pca_mean) @ pca_components.T
            features = (reduced - scaler_mean) / scaler_scale

        model = _carregar_mlp_do_checkpoint(global_artifact)
        model.eval()
        with torch.no_grad():
            previsoes_global = torch.expm1(model(features.float())).cpu().numpy().reshape(-1)
        optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=weight_decay)
        loss_fn = torch.nn.SmoothL1Loss(beta=0.5)

        y_log = torch.log1p(torch.tensor(targets, dtype=torch.float32).reshape(-1, 1))
        dataset = TensorDataset(features.float(), y_log)
        loader = DataLoader(dataset, batch_size=min(BATCH_SIZE_FINETUNING, len(dataset)), shuffle=True)

        from mlops.tracking import calcular_metricas_story_points, configurar_mlflow

        mlflow = configurar_mlflow("treino-especializado")
        with mlflow.start_run(run_name="rede-especializada"):
            mlflow.set_tag("avaliacao", "in-sample")
            id_rastreio = hashlib.sha256(uid.encode("utf-8")).hexdigest()[:16]
            mlflow.set_tag("user_id", id_rastreio)
            mlflow.log_params({
                "epochs": max(1, epochs),
                "lr": lr,
                "weight_decay": weight_decay,
                "batch_size": min(BATCH_SIZE_FINETUNING, len(dataset)),
                "pca_dims": int(pca_components.shape[0]),
                "amostras": len(textos),
                "projetos": int(metadata.get("total_projetos") or 0),
            })
            mlflow.log_metrics(
                calcular_metricas_story_points(
                    targets, previsoes_global, prefixo="rede_global_"
                )
            )
            model.train()
            for epoca in range(max(1, epochs)):
                erro_total = 0.0
                for batch_x, batch_y in loader:
                    optimizer.zero_grad()
                    loss = loss_fn(model(batch_x), batch_y)
                    loss.backward()
                    optimizer.step()
                    erro_total += loss.item() * len(batch_x)
                mlflow.log_metric(
                    "erro_treino", erro_total / len(dataset), step=epoca + 1
                )

            model.eval()
            with torch.no_grad():
                previsoes_especializadas = (
                    torch.expm1(model(features.float())).cpu().numpy().reshape(-1)
                )
            mlflow.log_metrics(
                calcular_metricas_story_points(
                    targets,
                    previsoes_especializadas,
                    prefixo="rede_especializada_",
                )
            )
            checkpoint = {
                **global_artifact,
                "model_state_dict": {
                    nome: tensor.detach().cpu() for nome, tensor in model.state_dict().items()
                },
                "user_id": uid,
                "num_samples": len(textos),
                "num_projects": int(metadata.get("total_projetos") or 0),
            }

            modelo_path.parent.mkdir(parents=True, exist_ok=True)
            temporario = modelo_path.with_suffix(".pt.tmp")
            torch.save(checkpoint, temporario)
            os.replace(temporario, modelo_path)
            mlflow.log_artifact(str(modelo_path), artifact_path="modelo")

            with _lock_usuario(uid):
                metadata_atual = _ler_metadata(metadata_path, email)
                metadata_atual["amostras_ultimo_treino"] = len(textos)
                metadata_atual["projetos_ultimo_treino"] = int(metadata_atual.get("total_projetos") or 0)
                metadata_atual["modelo_ativo"] = True
                metadata_atual["ultimo_treino_em"] = datetime.now(timezone.utc).isoformat()
                _salvar_json_atomico(metadata_path, metadata_atual)

            return modelo_path


def registrar_e_atualizar_modelo_usuario(
    email: str,
    texto: str,
    story_points: int,
    projeto_id: str | None = None,
    evento_id: str | None = None,
    *,
    sincrono: bool = False,
    modelo_global_path: Path = MODELO_GLOBAL_PATH,
    dir_datasets: Path = DIR_DATASETS_USUARIOS,
    dir_modelos: Path = DIR_MODELOS_USUARIOS,
    encode_fn: Callable[[Sequence[str]], Any] | None = None,
) -> dict[str, Any]:
    """Registra a conclusão da tarefa e dispara retreinamento se o gatilho for atingido."""
    metadata = registrar_amostra_usuario(
        email=email,
        texto=texto,
        story_points=story_points,
        projeto_id=projeto_id,
        evento_id=evento_id,
        dir_datasets=dir_datasets,
        dir_modelos=dir_modelos,
    )
    _, _, modelo_path = caminhos_usuario(email, dir_datasets, dir_modelos)

    if not deve_retreinar(metadata, modelo_path):
        return {**metadata, "treino_disparado": False}

    def _executar_treino() -> None:
        try:
            treinar_modelo_usuario(
                email=email,
                modelo_global_path=modelo_global_path,
                dir_datasets=dir_datasets,
                dir_modelos=dir_modelos,
                encode_fn=encode_fn,
            )
        except Exception as erro:
            print(f"Falha no fine-tuning especializado de {email}: {erro}")

    if sincrono:
        _executar_treino()
    else:
        threading.Thread(target=_executar_treino, daemon=True).start()

    return {**metadata, "treino_disparado": True}
