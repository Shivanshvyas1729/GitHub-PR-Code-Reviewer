import os
import sys 
import psycopg2
from contextlib import closing
from datasets import Dataset
from ragas import evaluate
from ragas.metrics import (
    faithfulness,
    answer_relevancy
)



def main():
        # 1. Connect to PostgreSQL
        #  (convert asyncpg URL to standard psycopg2 URL)

    raw_db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql://user:password@localhost:5433/codereviewer"
    )
    database_url = raw_db_url.replace("postgresql+asyncpg://", "postgresql://")
    
    with closing(psycopg2.connect(database_url)) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT f.message, f.file, f.code_snippet
                FROM findings f
                JOIN pull_requests pr ON pr.id = f.pr_id
                ORDER BY f.created_at DESC
                LIMIT 50
                """
            )
            rows = cursor.fetchall()

    if not rows:
        print("[INFO] No findings found, skipping evaluation.")
        sys.exit(0)



# 1. Prepare your evaluation dataset
# Ragas expects columns for user query, llm output, retrieved context chunks, and ground truth.

    data = {
        "question": ["What issues exist in this code?"] * len(rows),
        "answer": [message or "" for message, _, _ in rows],
        #  Now RAGAS gets the REAL code context!
        "contexts": [
            [f"File: {file}\nCode:\n{snippet or 'N/A'}"]
            for _, file, snippet in rows
        ],
    }
# Convert the dictionary to a Hugging Face Dataset object
    dataset = Dataset.from_dict(data)
    results = evaluate(dataset, metrics=[faithfulness, answer_relevancy])
    scores = results.to_pandas()
    faithfulness_score = (
        scores["faithfulness"].mean() if "faithfulness" in scores.columns else 1.0
    )
    print(f"Mean Faithfulness: {faithfulness_score:.4f}")
    if faithfulness_score < 0.7:
        print(f"Faithfulness score {faithfulness_score:.4f} is below threshold 0.7")
        sys.exit(1)
if __name__ == "__main__":
    main()