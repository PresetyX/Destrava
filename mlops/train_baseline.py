
# # Estimativa de story points a partir do texto das issues
#
# Este notebook treina e avalia uma **MLP** que estima os story points de uma issue a partir do campo `text`, representado por embeddings do BGE-M3.
#
# **Entrada:** `global_dataset_clean.csv`, com as colunas `text` e `y`.
#
# **Fluxo:**
# 1. Carregamento e filtragem das issues já limpas.
# 2. Geração ou carregamento dos embeddings.
# 3. Avaliação da configuração fixa com `KFold`.
# 4. Avaliação em uma divisão aleatória.
# 5. Treinamento do modelo definitivo com todos os registros e exportação do pré-processamento e dos pesos.
#
# **Configuração fixa:** PCA com 64 componentes, AdamW, SmoothL1, learning rate 0.001, weight decay 0.0001, dropout 0.1 e 16 épocas. Não há busca de hiperparâmetros nem early stopping.
#
# Execute as células em ordem. Os embeddings são armazenados em `embeddings_cache.npz` para evitar recalcular vetores quando os dados e parâmetros não mudarem.


# Dependência: instale com `python -m pip install sentence-transformers`


from pathlib import Path
import random
import time

import numpy as np
import pandas as pd
import torch
from torch import nn
from torch.utils.data import DataLoader, TensorDataset
from sklearn.decomposition import PCA
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import KFold, train_test_split

try:
    from IPython.display import display
except ImportError:
    display = print

# Arquivos
DATASET = Path(__file__).resolve().with_name("global_dataset_clean.csv")
EMB_CACHE = Path("embeddings_cache.npz")
MODEL_FILE = Path("modelos/rede_neural.pt")

# Texto e embeddings
ENCODER = "BAAI/bge-m3"
MAX_SEQ_LEN = 512
ENCODE_BATCH = 32
MAX_CHARS = 4000

# Avaliação
SPLITS = ["random"]
TEST_FRACTION = 0.20
CV_SPLITS = 5

# Treinamento
SEED = 42
BATCH_SIZE = 256
BEST_EPOCH = 16
config = {
    "pca_dims": 64,
    "optimizer": "AdamW",
    "loss": "SmoothL1",
    "lr": 0.001,
    "weight_decay": 0.0001,
    "dropout": 0.1,
}

DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")
LOG_MIN, LOG_MAX = np.log1p(1), np.log1p(100)


def set_seed(seed=SEED):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


set_seed()
print("Dispositivo:", DEVICE)
print("Configuração:", config, "| épocas:", BEST_EPOCH)


# ============================================================
# CARGA E FILTRAGEM
# ============================================================

df = pd.read_csv(DATASET)
n_initial = len(df)
df["storypoints"] = pd.to_numeric(df["storypoints"], errors="coerce")
df = df[(df["storypoints"] > 0) & (df["storypoints"] <= 30)]
df = df.reset_index(drop=True)

print(f"Issues: {n_initial} -> {len(df)}")
print("Exemplo de texto limpo:\n", df["text"].iloc[0][:300])


# ============================================================
# EMBEDDINGS (COM CACHE)
# ============================================================

from sentence_transformers import SentenceTransformer


def encode_texts(texts):
    encoder = SentenceTransformer(ENCODER, device=DEVICE.type)
    encoder.max_seq_length = MAX_SEQ_LEN
    return encoder.encode(
        texts,
        batch_size=ENCODE_BATCH,
        normalize_embeddings=True,
        show_progress_bar=True,
        convert_to_numpy=True,
    ).astype(np.float32)


keys = df["text"].to_numpy()
emb = None

if EMB_CACHE.exists():
    cached = np.load(EMB_CACHE, allow_pickle=True)
    cache_matches = (
        str(cached["encoder"]) == ENCODER
        and int(cached["max_len"]) == MAX_SEQ_LEN
        and int(cached["max_chars"]) == MAX_CHARS
        and np.array_equal(cached["keys"], keys)
    )
    if cache_matches:
        emb = cached["emb"]
        print("Embeddings carregados do cache.")

if emb is None:
    start = time.time()
    emb = encode_texts(df["text"].tolist())
    np.savez(
        EMB_CACHE,
        emb=emb,
        keys=keys,
        encoder=ENCODER,
        max_len=MAX_SEQ_LEN,
        max_chars=MAX_CHARS,
    )
    print(f"Embeddings gerados em {time.time() - start:.0f}s")

print("Formato dos embeddings:", emb.shape)


# ============================================================
# PRÉ-PROCESSAMENTO
# ============================================================


def fit_text_features(embeddings, fit_idx, transform_idx, n_components):
    """Ajusta PCA e scaler somente nos dados de treino."""
    n_components = min(n_components, embeddings.shape[1], len(fit_idx) - 1)
    if n_components < 1:
        raise ValueError("Amostras insuficientes para ajustar o PCA.")

    pca = PCA(n_components=n_components, random_state=SEED)
    z_fit = pca.fit_transform(embeddings[fit_idx])
    z_transform = pca.transform(embeddings[transform_idx])
    scaler = StandardScaler().fit(z_fit)

    return (
        scaler.transform(z_fit).astype(np.float32),
        scaler.transform(z_transform).astype(np.float32),
        pca,
        scaler,
    )


# ============================================================
# MLP E TREINAMENTO
# ============================================================

class MLP(nn.Module):
    def __init__(self, input_size, dropout=config["dropout"]):
        super().__init__()
        self.network = nn.Sequential(
            nn.Linear(input_size, 64),
            nn.ReLU(),
            nn.Dropout(dropout),
            nn.Linear(64, 32),
            nn.ReLU(),
            nn.Linear(32, 16),
            nn.ReLU(),
            nn.Linear(16, 1),
        )

    def forward(self, x):
        return self.network(x)


def train_fixed_epochs(X_train, y_train, config, epochs=BEST_EPOCH):
    """Treina a MLP pelo número fixo de épocas definido na configuração."""
    if config["optimizer"] != "AdamW" or config["loss"] != "SmoothL1":
        raise ValueError("Esta versão utiliza exclusivamente AdamW e SmoothL1.")

    model = MLP(X_train.shape[1], dropout=config["dropout"]).to(DEVICE)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=config["lr"],
        weight_decay=config["weight_decay"],
    )
    loss_fn = nn.SmoothL1Loss(beta=0.5)

    dataset = TensorDataset(
        torch.tensor(X_train, dtype=torch.float32),
        torch.tensor(np.log1p(y_train).reshape(-1, 1), dtype=torch.float32),
    )
    loader = DataLoader(dataset, batch_size=BATCH_SIZE, shuffle=True)

    for _ in range(epochs):
        model.train()
        for batch_x, batch_y in loader:
            batch_x = batch_x.to(DEVICE)
            batch_y = batch_y.to(DEVICE)
            optimizer.zero_grad()
            loss = loss_fn(model(batch_x), batch_y)
            loss.backward()
            optimizer.step()

    return model


def predict_model(model, X):
    model.eval()
    with torch.no_grad():
        x = torch.tensor(X, dtype=torch.float32, device=DEVICE)
        pred_log = model(x).cpu().numpy().ravel()
    return np.expm1(np.clip(pred_log, LOG_MIN, LOG_MAX))


def calculate_metrics(y_true, y_pred):
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    errors = y_true - y_pred
    squared_errors = errors ** 2
    total_sum_squares = np.sum((y_true - np.mean(y_true)) ** 2)

    # MSLE exige valores não negativos. As previsões da MLP já são positivas
    # por causa da transformação expm1 aplicada em predict_model.
    y_true_msle = np.maximum(y_true, 0)
    y_pred_msle = np.maximum(y_pred, 0)
    msle = np.mean((np.log1p(y_true_msle) - np.log1p(y_pred_msle)) ** 2)

    # CD: coeficiente de determinação (R²).
    r2 = 1 - np.sum(squared_errors) / total_sum_squares if total_sum_squares > 0 else np.nan

    return {
        "MAE": float(np.mean(np.abs(errors))),
        "MdAE": float(np.median(np.abs(errors))),
        "RMSE": float(np.sqrt(np.mean(squared_errors))),
        "CD": float(r2),
        "MSLE": float(msle),
    }


def percentage_reduction(baseline_error, model_error):
    """Redução percentual do erro em relação ao baseline; positivo é melhor."""
    if baseline_error == 0:
        return np.nan
    return float((baseline_error - model_error) / baseline_error * 100)


# ============================================================
# AVALIAÇÃO DA CONFIGURAÇÃO FIXA COM KFOLD
# ============================================================

n_splits = min(CV_SPLITS, len(df))
if n_splits < 2:
    raise ValueError("KFold exige pelo menos duas issues para validação.")

cv = KFold(n_splits=n_splits, shuffle=True, random_state=SEED)
y_all = df["storypoints"].to_numpy(dtype=float)
fold_maes = []

for fold, (fit_idx, val_idx) in enumerate(cv.split(df), start=1):

    X_fit, X_val, _, _ = fit_text_features(
        emb, fit_idx, val_idx, config["pca_dims"]
    )
    set_seed(SEED + fold)
    model = train_fixed_epochs(X_fit, y_all[fit_idx], config, BEST_EPOCH)
    predictions = predict_model(model, X_val)
    mae = calculate_metrics(y_all[val_idx], predictions)["MAE"]
    fold_maes.append(mae)
    print(f"Fold {fold}: MAE={mae:.4f}")

mean_cv_mae = float(np.mean(fold_maes))
std_cv_mae = float(np.std(fold_maes))
cv_results = pd.DataFrame([{
    **config,
    "epochs": BEST_EPOCH,
    "mean_MAE": mean_cv_mae,
    "std_MAE": std_cv_mae,
}])
display(cv_results)
cv_results.to_csv("avaliacao_kfold_config_fixa.csv", index=False)
print(f"MAE médio KFold: {mean_cv_mae:.4f} ± {std_cv_mae:.4f}")


# Divisão aleatória para avaliação final.

def make_random_holdout(data, test_fraction=TEST_FRACTION, seed=SEED):
    indices = np.arange(len(data))
    return train_test_split(
        indices, test_size=test_fraction, random_state=seed, shuffle=True
    )

split_builders = {
    "random": lambda: make_random_holdout(df),
}

all_metric_rows = []
all_error_frames = []

for split_number, split_name in enumerate(SPLITS):
    train_idx, test_idx = split_builders[split_name]()

    print(f"\n{'=' * 90}\n{split_name.upper()}")
    print(
        f"Treino: {len(train_idx)} issues | Teste: {len(test_idx)} issues"
    )

    X_train, X_test, _, _ = fit_text_features(
        emb, train_idx, test_idx, config["pca_dims"]
    )
    set_seed(SEED + 10_000 + split_number)
    model = train_fixed_epochs(X_train, y_all[train_idx], config, BEST_EPOCH)

    y_test = y_all[test_idx]
    y_pred = predict_model(model, X_test)
    metrics = calculate_metrics(y_test, y_pred)

    # Baseline de mediana calculado apenas com os dados de treino.
    # Ele é usado para calcular as reduções, mas não aparece como linha na tabela.
    median_prediction = np.full_like(y_test, np.median(y_all[train_idx]), dtype=float)
    median_metrics = calculate_metrics(y_test, median_prediction)

    table_row = {
        "Split": split_name,
        "Modelo": "MLP só embedding",
        "MAE": metrics["MAE"],
        "MdAE": metrics["MdAE"],
        "RMSE": metrics["RMSE"],
        "CD": metrics["CD"],
        "MSLE": metrics["MSLE"],
        "Redução do MAE vs mediana (%)": percentage_reduction(
            median_metrics["MAE"], metrics["MAE"]
        ),
        "Redução do MSLE vs mediana (%)": percentage_reduction(
            median_metrics["MSLE"], metrics["MSLE"]
        ),
    }
    all_metric_rows.append({
        **table_row,
        "split": split_name,
        **metrics,
        "MAE_mediana_baseline": median_metrics["MAE"],
        "MSLE_mediana_baseline": median_metrics["MSLE"],
        "n_treino": len(train_idx),
        "n_teste": len(test_idx),
        "epocas": BEST_EPOCH,
    })
    print(
        f"MAE={metrics['MAE']:.4f} | MdAE={metrics['MdAE']:.4f} | "
        f"RMSE={metrics['RMSE']:.4f} | CD (R²)={metrics['CD']:.4f} | "
        f"MSLE={metrics['MSLE']:.4f}"
    )

    errors = df.iloc[test_idx][["text"]].copy()
    errors["y_real"] = y_test
    errors["y_previsto"] = y_pred
    errors["erro_absoluto"] = np.abs(y_test - y_pred)
    errors["split"] = split_name
    worst_10 = errors.nlargest(10, "erro_absoluto")
    all_error_frames.append(worst_10)
    worst_10.to_csv(f"10_maiores_erros_{split_name}.csv", index=False)

    print(f"\n10 maiores erros ({split_name}):")
    for rank, (_, row) in enumerate(worst_10.iterrows(), start=1):
        print(
            f"\n#{rank} | {row['text'][:200]}\n"
            f"Real: {row['y_real']} | Previsto: {row['y_previsto']:.3f} | "
            f"Erro: {row['erro_absoluto']:.3f}"
        )

final_results = pd.DataFrame(all_metric_rows).sort_values("split").reset_index(drop=True)
display(final_results)
final_results.to_csv("resultados_teste_final_random_mlp.csv", index=False)

# Tabela compacta solicitada: somente a MLP com embeddings, sem linhas
# separadas para o baseline de mediana ou para uma MLP sem embeddings.
table_columns = [
    "Split",
    "Modelo",
    "MAE",
    "MdAE",
    "RMSE",
    "CD",
    "MSLE",
    "Redução do MAE vs mediana (%)",
    "Redução do MSLE vs mediana (%)",
]
metrics_table = final_results[table_columns].copy()
display(metrics_table)
metrics_table.to_csv("tabela_metricas_mlp_embedding.csv", index=False)

all_worst_10 = pd.concat(all_error_frames, ignore_index=True)
all_worst_10.to_csv("10_maiores_erros_random_mlp.csv", index=False)


# Treinamento definitivo e exportação
# O arquivo `modelos/rede_neural.pt` contém os pesos da MLP, os parâmetros do PCA e do scaler e os metadados necessários para reproduzir o pré-processamento na inferência. Não há nova busca, validação ou early stopping.

all_indices = np.arange(len(df))
features, _, pca, scaler = fit_text_features(
    emb, all_indices, all_indices, config["pca_dims"]
)

set_seed()
model = train_fixed_epochs(features, y_all, config, BEST_EPOCH)

MODEL_FILE.parent.mkdir(parents=True, exist_ok=True)
checkpoint = {
    "model_state_dict": {
        name: tensor.detach().cpu()
        for name, tensor in model.state_dict().items()
    },
    "model_class": "MLP",
    "input_size": int(features.shape[1]),
    "embedding_model": ENCODER,
    "max_seq_len": MAX_SEQ_LEN,
    "max_chars": MAX_CHARS,
    "pca_components": torch.tensor(pca.components_, dtype=torch.float32),
    "pca_mean": torch.tensor(pca.mean_, dtype=torch.float32),
    "scaler_mean": torch.tensor(scaler.mean_, dtype=torch.float32),
    "scaler_scale": torch.tensor(scaler.scale_, dtype=torch.float32),
    "target_transform": "log1p",
    "prediction_transform": "expm1",
}
torch.save(checkpoint, MODEL_FILE)

print("Modelo salvo em:", MODEL_FILE.resolve())
print(f"Registros: {len(df)} | PCA: {features.shape[1]} componentes")
print("Configuração:", config, "| épocas:", BEST_EPOCH)
