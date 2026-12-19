import os
from celery import Celery
import httpx

redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

app = Celery("learner", broker=redis_url, backend=redis_url)

app.conf.task_routes = {
    "trigger_learning": {"queue": "learning"},
}


@app.task(name="trigger_learning")
def trigger_learning(repo_full_name: str, pr_id: str):
    """Dispatched by Webhook when a PR merges. Calls Learner Service /learn endpoint."""
    with httpx.Client(timeout=60.0) as client:
        response = client.post(
            "http://learner:8004/learn",
            json={"repo_full_name": repo_full_name, "pr_id": pr_id},
        )
        response.raise_for_status()
