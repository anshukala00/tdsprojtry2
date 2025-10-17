from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import os, json, asyncio
from utils.generator import generate_app
from utils.github_utils import create_repo_and_push
from utils.deployer import notify_evaluation_api
from dotenv import load_dotenv
from git import Repo
import shutil
import time


load_dotenv()


app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
SECRET = os.getenv("APP_SECRET", "abcdef")

# Location for task -> repo mapping. Use env override so containers with read-only
# application roots can place the file in a writable location (for example /tmp).
json_file = os.getenv("TASK_MAP_PATH", "/tmp/task_repo_mapping.json")


def _safe_load_task_map(path):
    try:
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as e:
        # Log and continue with empty mapping. This avoids crashes in read-only
        # environments or when the file is corrupted/unreadable.
        print(f"⚠️ Could not read task map at {path}: {e}", flush=True)
    return {}


# Load existing data (falls back to empty mapping on error)
task_map = _safe_load_task_map(json_file)

@app.get("/")
async def root():
    return JSONResponse({"message": "Hello! Everything's Okay"},
                        status_code=200)

def update_task_map(task, round_):
    print(f"⚙️ Processing task '{task}' (Round {round_})", flush=True)
    
    # Generate a unique repo name based on task and current timestamp
    timestamp = str(time.time()).replace('.', '')
    repo_name = f"{task}-{timestamp}"
    
    # Check if the task exists in the mapping
    if task in task_map:
        if round_ == 1:
            # Overwrite the existing entry for round 1
            task_map[task] = {"repo_name": repo_name, "rounds": [1]}
            print(f"🔄 Overwritten task '{task}' for Round 1.")
        elif round_ == 2:
            # Check if round 1 exists
            if 1 in task_map[task]["rounds"]:
                # Add round 2
                task_map[task]["rounds"].append(2)
                print(f"🔄 Added Round 2 to task '{task}'.")
            else:
                # Create a new entry for round 2
                task_map[task] = {"repo_name": repo_name, "rounds": [1, 2]}
                print(f"🔄 Created new entry for task '{task}' with Round 2.")
    else:
        # Create a new entry for the task
        task_map[task] = {"repo_name": repo_name, "rounds": [round_]}
        print(f"➕ Created new entry for task '{task}'.")

    # Save the updated mapping to the JSON file. Try the configured path first.
    try:
        os.makedirs(os.path.dirname(json_file), exist_ok=True)
        with open(json_file, 'w', encoding='utf-8') as f:
            json.dump(task_map, f, indent=2)
        print(f"✅ Task mapping updated successfully at {json_file}.")
        return
    except Exception as e:
        print(f"⚠️ Failed to write task map to {json_file}: {e}", flush=True)

    # Fallback: try writing to /tmp
    fallback = f"/tmp/task_repo_mapping_{int(time.time())}.json"
    try:
        with open(fallback, 'w', encoding='utf-8') as f:
            json.dump(task_map, f, indent=2)
        print(f"✅ Task mapping written to fallback path {fallback}.")
    except Exception as e:
        # Last resort: log the failure but don't raise so the service stays up.
        print(f"❌ Failed to persist task mapping to fallback {fallback}: {e}", flush=True)


@app.post("/api/task")
async def receive_task(req: Request, background_tasks: BackgroundTasks):
    data = await req.json()

    # Verify secret
    if data.get("secret") != SECRET:
        return JSONResponse({"error": "Invalid secret"}, status_code=403)

    round_ = int(data.get("round", 1))
    task = data.get("task")

    response = {"status": "received", "task": task, "round": round_}
    print(f"✅ Received task '{task}' for round {round_}", flush=True)

    # Run process_task in background
    background_tasks.add_task(asyncio.run, process_task(data))

    return JSONResponse(response, status_code=200)

async def process_task(data):
    task = data["task"]
    round_ = int(data.get("round", 1))
    brief = data.get("brief", "No brief provided.")
    attachments = data.get("attachments", [])
    checks = data.get("checks", [])

    print(f"⚙️ Processing task '{task}' (Round {round_})", flush=True)

    update_task_map(task, round_)
    repo_name = task_map[task]["repo_name"]


    # Step 1: Generate new or modified app
    try:
        app_dir = await generate_app(repo_name, brief, attachments, checks)
        print(f"✅ App generated/updated at: {app_dir}", flush=True)
    except Exception as e:
        print(f"⚠️ App generation failed: {e}", flush=True)
        app_dir = None

    repo_url = commit_sha = pages_url = None

    # Step 2: If app generation succeeded, push to GitHub
    if app_dir:
        try:
            if round_ == 1:
                repo_url, commit_sha, pages_url = create_repo_and_push(repo_name, app_dir)
            else:
                repo_url, commit_sha, pages_url = update_existing_repo(repo_name, app_dir)
        except Exception as e:
            print(f"⚠️ GitHub push failed: {e}", flush=True)

    # Step 3: Notify evaluation API, retry internally, no crash if fails
    try:
        b = notify_evaluation_api(
            evaluation_url=data.get("evaluation_url", ""),
            email=data.get("email", ""),
            task=task,
            round_=round_,
            nonce=data.get("nonce", ""),
            repo_url=repo_url,
            commit_sha=commit_sha,
            pages_url=pages_url
        )
    except Exception as e:
        print(f"⚠️ Evaluation API notification failed: {e}", flush=True)
        b = None

    print(f"✅ Round {round_} for task '{task}' completed! Response: {b}", flush=True)


from git import Repo, GitCommandError

def update_existing_repo(task, app_dir):
    # Clone the existing repository into a writable work directory (e.g., /tmp)
    github_username = os.getenv("GITHUB_USER")
    github_token = os.getenv("GITHUB_TOKEN")
    work_root = os.getenv("TASK_WORK_DIR", "/tmp")

    timestamp = str(int(time.time()))
    clone_dir = os.path.join(work_root, f"{task}_repo_{timestamp}")
    os.makedirs(clone_dir, exist_ok=True)

    safe_clone_url = f"https://github.com/{github_username}/{task}.git"
    # Use token-authenticated clone URL if token provided
    if github_token:
        clone_url = f"https://{github_token}@github.com/{github_username}/{task}.git"
    else:
        clone_url = safe_clone_url

    try:
        print(f"🔄 Cloning {safe_clone_url} into {clone_dir}", flush=True)
        Repo.clone_from(clone_url, clone_dir)
    except Exception as e:
        # If clone fails, raise so caller can handle (no changes applied)
        print(f"❌ Failed to clone repo {safe_clone_url}: {e}", flush=True)
        raise

    repo = Repo(clone_dir)

    # Ensure on 'main' branch (adjust if your primary branch differs)
    branch_name = 'main'
    try:
        if repo.active_branch.name != branch_name:
            repo.git.checkout(branch_name)
    except Exception:
        # If branch checkout fails, attempt to create/checkout main
        try:
            repo.git.checkout('-B', branch_name)
        except Exception:
            pass

    # Copy new files from app_dir into the cloned repo, skipping .git
    for root, _, files in os.walk(app_dir):
        if '.git' in root.split(os.sep):
            continue

        for f in files:
            src = os.path.join(root, f)
            rel_path = os.path.relpath(src, app_dir)
            dest = os.path.join(clone_dir, rel_path)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                tmp_dest = dest + ".tmp"
                shutil.copy2(src, tmp_dest)
                os.replace(tmp_dest, dest)
            except PermissionError:
                print(f"⚠️ Permission denied for {dest}, skipping.")
            except shutil.SameFileError:
                pass

    # Update README in cloned repo
    readme_path = os.path.join(clone_dir, "README.md")
    try:
        with open(readme_path, "a", encoding="utf-8") as f:
            f.write(f"\n\n### Round {int(time.time())}\nUpdated according to new brief.\n")
    except Exception:
        # If README doesn't exist or is not writable, skip gracefully
        pass

    # Commit & push changes from the clone
    try:
        repo.git.add(A=True)
        try:
            repo.index.commit("Round update: modified as per new brief")
        except GitCommandError:
            print("⚠️ No changes to commit.")

        origin = repo.remote(name="origin")
        origin.push(refspec=f"{branch_name}:{branch_name}")
    except Exception as e:
        print(f"❌ Failed to push updates for {task}: {e}", flush=True)
        # Attempt to continue to build return values

    commit_sha = None
    try:
        commit_sha = repo.head.commit.hexsha
    except Exception:
        commit_sha = None

    pages_url = f"https://{github_username}.github.io/{task}/"

    # Clean up the temporary clone directory
    try:
        shutil.rmtree(clone_dir)
    except Exception:
        # If cleanup fails, don't raise — leave it to the environment
        pass

    return safe_clone_url, commit_sha, pages_url


