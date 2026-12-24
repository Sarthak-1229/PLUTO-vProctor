"""Train and evaluate the answer-relevance classifier with hard negatives.

Implements Section 2B.4 Item 3 of docs/spec/2B-dataset.md:
Features: MiniLM cosine, TF-IDF cosine, keyword recall, length ratio, BM25.
Models: Logistic Regression vs Gradient Boosting.
Reports: Accuracy, Precision, Recall, F1, ROC-AUC on test split.
Use --save-candidate to write a separate offline candidate. The active model stays unchanged.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import joblib
import numpy as np
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

# Ensure root in sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from backend.app.algorithms.bm25 import BM25
from backend.app.algorithms.similarity import TFIDFVectorizer, cosine_similarity, tokenize
from backend.app.config import settings

QUESTIONS_JSON = settings.PROCESSED_DATA_DIR / "questions.json"
MODELS_DIR = settings.PROCESSED_DATA_DIR / "models"
MODEL_OUT = MODELS_DIR / "answer_relevance_model.joblib"
CANDIDATE_OUT = MODELS_DIR / "answer_relevance_model.candidate.joblib"


def score_bm25_against_reference(candidate_text: str, reference_text: str) -> float:
    """Match AnswerEvaluationService._score_bm25_against_reference exactly."""
    if not candidate_text or not reference_text:
        return 0.0
    try:
        ref_bm25 = BM25().fit([reference_text])
        return float(ref_bm25.score(candidate_text, 0))
    except Exception:
        return 0.0


def extract_pair_features(
    q_text: str,
    a_text: str,
    ref_text: str,
    exp_keywords: List[str],
    tfidf_vec: TFIDFVectorizer,
    q_emb: np.ndarray,
    a_emb: np.ndarray,
) -> List[float]:
    """Compute 5 dense multimodal features matching inference in AnswerEvaluationService."""
    # 1. MiniLM embedding cosine (candidate answer vs reference answer)
    emb_sim = float(np.dot(q_emb, a_emb) / (np.linalg.norm(q_emb) * np.linalg.norm(a_emb) + 1e-9))

    # 2. TF-IDF cosine (question vs candidate answer)
    qv = tfidf_vec.transform(q_text)
    av = tfidf_vec.transform(a_text)
    tfidf_sim = float(cosine_similarity(qv, av))

    # Match inference on multiword concepts, minor spelling errors and empty keyword lists.
    from backend.app.algorithms.edit_distance import levenshtein
    a_tokens = set(tokenize(a_text))
    def keyword_match(raw: str) -> bool:
        kw = raw.strip().lower()
        if not kw:
            return False
        if " " in kw:
            return kw in a_text.lower() or all(token in a_tokens for token in kw.split())
        return any(token == kw or (len(token) > 3 and levenshtein(token, kw) <= 1) for token in a_tokens)
    kw_recall = sum(keyword_match(kw) for kw in exp_keywords) / max(1, len(exp_keywords))

    # 4. Answer length ratio (min/max of words)
    q_len = max(1, len(q_text.split()))
    a_len = max(1, len(a_text.split()))
    len_ratio = min(q_len, a_len) / float(max(q_len, a_len))

    # 5. BM25 score against THIS question's reference answer (BE-4 fixed!)
    bm25_val = score_bm25_against_reference(a_text, ref_text)

    return [emb_sim, tfidf_sim, kw_recall, len_ratio, bm25_val]


def build_dataset_split(
    q_list: List[Dict[str, Any]],
    tfidf_vec: TFIDFVectorizer,
    st_model,
) -> Tuple[np.ndarray, np.ndarray]:
    """Create positive, partial-positive, and hard-negative pairs from a question split."""
    random.seed(42)
    a_texts = [q["answer"] for q in q_list]
    a_embs = st_model.encode(a_texts, normalize_embeddings=True, show_progress_bar=False)

    domain_groups: Dict[str, List[int]] = {}
    for i, q in enumerate(q_list):
        dom = q.get("domain", "General")
        domain_groups.setdefault(dom, []).append(i)

    X = []
    y = []

    for i, q in enumerate(q_list):
        ref_ans = q["answer"]
        # Positive pair (label = 1): full reference answer
        feat_pos = extract_pair_features(
            q["question"], ref_ans, ref_ans, q.get("expected_keywords", []),
            tfidf_vec, a_embs[i], a_embs[i],
        )
        X.append(feat_pos)
        y.append(1)

        # Partial positive (label = 1): first half of reference answer (reduces overfitting to exact match)
        words = ref_ans.split()
        if len(words) >= 10:
            partial_text = " ".join(words[: max(6, len(words) // 2)])
            p_emb = st_model.encode([partial_text], normalize_embeddings=True, show_progress_bar=False)[0]
            feat_part = extract_pair_features(
                q["question"], partial_text, ref_ans, q.get("expected_keywords", []),
                tfidf_vec, a_embs[i], p_emb,
            )
            X.append(feat_part)
            y.append(1)

        # Hard negative pair from same domain (label = 0)
        dom = q.get("domain", "General")
        group = domain_groups.get(dom, [])
        candidates = [idx for idx in group if idx != i]
        neg_idx = random.choice(candidates) if candidates else random.choice([idx for idx in range(len(q_list)) if idx != i])

        feat_neg = extract_pair_features(
            q["question"], q_list[neg_idx]["answer"], ref_ans, q.get("expected_keywords", []),
            tfidf_vec, a_embs[i], a_embs[neg_idx],
        )
        X.append(feat_neg)
        y.append(0)

    return np.array(X), np.array(y)


def main():
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--save-candidate", action="store_true", help="Write candidate model without overwriting legacy .joblib")
    args = parser.parse_args()

    print("=" * 80)
    print(f"{'PLUTO vProctor: Answer Relevance Classifier Evaluation (BE-4 Fixed BM25)':^80}")
    print("=" * 80)

    with open(QUESTIONS_JSON, "r", encoding="utf-8") as f:
        all_q = json.load(f)

    train_q = [q for q in all_q if q.get("split") == "train"]
    val_q = [q for q in all_q if q.get("split") == "val"]
    test_q = [q for q in all_q if q.get("split") == "test"]

    print(f"Data splits: Train={len(train_q)}, Val={len(val_q)}, Test={len(test_q)}")

    # Fit TF-IDF on TRAIN split only
    train_corpus = [q["answer"] for q in train_q]
    tfidf_vec = TFIDFVectorizer()
    tfidf_vec.fit(train_corpus)

    from sentence_transformers import SentenceTransformer
    st_model = SentenceTransformer("all-MiniLM-L6-v2", device="cpu")

    print("\nExtracting multimodal features on train split (with hard negatives)...")
    X_train, y_train = build_dataset_split(train_q, tfidf_vec, st_model)
    print(f"Generated train feature matrix: {X_train.shape}")

    print("Extracting multimodal features on val split...")
    X_val, y_val = build_dataset_split(val_q, tfidf_vec, st_model)

    # Fit candidates strictly on TRAIN
    lr = LogisticRegression(C=2.0, max_iter=300, random_state=42)
    lr.fit(X_train, y_train)
    gb = GradientBoostingClassifier(n_estimators=100, learning_rate=0.1, max_depth=3, random_state=42)
    gb.fit(X_train, y_train)

    # Select best on VAL only
    val_scores = []
    print("\nVAL Split Selection:")
    for name, m in [("Logistic Regression", lr), ("Gradient Boosting", gb)]:
        vp = m.predict(X_val)
        vprob = m.predict_proba(X_val)[:, 1]
        vf1 = f1_score(y_val, vp)
        vauc = roc_auc_score(y_val, vprob)
        print(f"  {name:<22} | Val Acc={accuracy_score(y_val, vp)*100:.1f}% | Val F1={vf1*100:.1f}% | Val AUC={vauc:.3f}")
        val_scores.append((vauc, vf1, name, m))

    val_scores.sort(reverse=True)
    # Prefer interpretable LogisticRegression unless GB wins clearly on Val AUC
    selected_name, selected_model = "Logistic Regression", lr
    if val_scores[0][2] == "Gradient Boosting" and (val_scores[0][0] - roc_auc_score(y_val, lr.predict_proba(X_val)[:, 1])) > 0.015:
        selected_name, selected_model = val_scores[0][2], val_scores[0][3]
    print(f"Selected on VAL: {selected_name}")
    if hasattr(selected_model, "coef_"):
        print(f"Candidate coefs: {selected_model.coef_}, intercept: {selected_model.intercept_}")

    print("Extracting multimodal features on strictly held-out test split...")
    X_test, y_test = build_dataset_split(test_q, tfidf_vec, st_model)

    # Compare legacy model (with legacy 0.0 BM25 slot vs raw BM25) if present
    if MODEL_OUT.exists():
        legacy = joblib.load(MODEL_OUT)
        print(f"\nLegacy model coefs: {getattr(legacy, 'coef_', None)}, intercept: {getattr(legacy, 'intercept_', None)}")
        X_test_legacy0 = X_test.copy()
        X_test_legacy0[:, 4] = 0.0
        p0 = legacy.predict(X_test_legacy0)
        pr0 = legacy.predict_proba(X_test_legacy0)[:, 1]
        print(f"Legacy (BM25=0.0 slot)   | Acc={accuracy_score(y_test, p0)*100:.1f}% | F1={f1_score(y_test, p0)*100:.1f}% | AUC={roc_auc_score(y_test, pr0):.3f}")

    # Only the validation winner is evaluated against the legacy baseline.
    print("\n" + "-" * 80)
    header = f"{'Model (TEST)':<24} | {'Accuracy':<10} | {'Precision':<10} | {'Recall':<10} | {'F1-Score':<10} | {'ROC-AUC':<10}"
    print(header)
    print("-" * 80)
    for name, m in [(selected_name, selected_model)]:
        preds = m.predict(X_test)
        probs = m.predict_proba(X_test)[:, 1]
        print(
            f"{name:<24} | {accuracy_score(y_test, preds)*100:<9.1f}% | "
            f"{precision_score(y_test, preds)*100:<9.1f}% | {recall_score(y_test, preds)*100:<9.1f}% | "
            f"{f1_score(y_test, preds)*100:<9.1f}% | {roc_auc_score(y_test, probs):<10.3f}"
        )
    print("-" * 80)

    # Answer-score ordering sanity check (Reference > Partial > Vague > Off-topic >= Empty)
    sample_q = val_q[0]
    ref_text = sample_q["answer"]
    ref_words = ref_text.split()
    samples = [
        ("Reference", ref_text),
        ("Partial", " ".join(ref_words[: max(6, len(ref_words) // 2)])),
        ("Vague", "It is generally a good practice used in systems to improve quality and performance."),
        ("Off-topic", "To bake a chocolate cake you need flour, sugar, eggs, butter, and an oven at 180 degrees."),
        ("Empty", ""),
    ]
    ref_emb = st_model.encode([ref_text], normalize_embeddings=True, show_progress_bar=False)[0]
    print("\nOrdering Test (score = P(relevant) * 100):")
    ordered_scores = {}
    for label, txt in samples:
        if not txt.strip():
            sc = 0.0
        else:
            t_emb = st_model.encode([txt], normalize_embeddings=True, show_progress_bar=False)[0]
            fvec = [extract_pair_features(sample_q["question"], txt, ref_text, sample_q.get("expected_keywords", []), tfidf_vec, ref_emb, t_emb)]
            sc = float(selected_model.predict_proba(fvec)[0][1] * 100.0)
        ordered_scores[label] = round(sc, 2)
        print(f"  {label:<10}: {sc:6.2f}")
    ok_order = (
        ordered_scores["Reference"] > ordered_scores["Partial"]
        and ordered_scores["Partial"] > ordered_scores["Vague"]
        and ordered_scores["Vague"] > ordered_scores["Off-topic"]
        and ordered_scores["Off-topic"] >= ordered_scores["Empty"]
    )
    print(f"Ordering Check PASSED: {ok_order}")

    if args.save_candidate:
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        if CANDIDATE_OUT.exists():
            raise FileExistsError("Existing candidate preserved. Review it before saving another.")
        joblib.dump(selected_model, CANDIDATE_OUT)
        print(f"Saved candidate model to {CANDIDATE_OUT}")

    from sklearn.metrics import confusion_matrix
    cm = confusion_matrix(y_test, selected_model.predict(X_test))
    print(f"\nTest Confusion Matrix ({selected_name}):")
    print(f"  TN={cm[0, 0]}, FP={cm[0, 1]}, FN={cm[1, 0]}, TP={cm[1, 1]}")
    print("\nAnswer relevance evaluation completed successfully.")


if __name__ == "__main__":
    main()
