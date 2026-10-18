import os 
import httpx 
from celery import Celery 

redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")



app = Celery(
    'webhook',
    broker=redis_url, #A queue that holds task messages until a worker takes them
    backend=redis_url,   # Optional. Stores task state and return values so you can look them up later
)



# Route tasks to specific queues
app.conf.task_routes = {
    "analyze_pr": {"queue": "webhook"},
    "trigger_learning": {"queue": "learning"},
}


@app.task(name="analyze_pr")
def analyze_pr(pr_id:str,pr_number:int,repo_full_name:str,head_sha:str,installation_id:int):

    with httpx.Client() as client:
        client.post(
          "http://orchestrator:8002/analyze",
          json = {
            "pr_id":pr_id,
            "pr_number":pr_number,
            "repo_full_name":repo_full_name,
            "head_sha":head_sha,
            "installation_id":installation_id,

          }, 
          timeout=120,
        )


@app.task(name= "trigger_learning")
def trigger_learning(repo_full_name:str,pr_id:str):
    with httpx.Client() as client:
        client.post(
            "http://learner:8004/learn",
            json= {
                "repo_full_name":repo_full_name,
                "pr_id":pr_id,
            },

            timeout=60
        )