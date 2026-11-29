# Day 89 -- Production AI Agents: KubeHealer and AIOps

## Task
I have built agents that diagnose problems. Today I built one that fixes them -- autonomously. KubeHealer is a production-grade AI agent that scans your Kubernetes cluster for broken pods, diagnoses the root cause using Gemini, proposes fixes, and applies them with your approval. It uses Temporal for durable execution -- meaning if the agent crashes mid-repair, it picks up exactly where it left off.

This is AIOps -- AI-powered operations. Not a chatbot. A system that watches, reasons, and acts.

Reference: https://github.com/TrainWithShubham/agentic-ai-for-devops -- modules 4, 5
KubeHealer repo: https://github.com/TrainWithShubham/kubehealer

---

## LLM Provider Migration: Anthropic Claude to Google Gemini

The original repo defaulted to Claude, which requires a paid API balance. Rather than getting blocked on billing, I refactored the Temporal LLM activities (`llm_activities.py` and `chat_activities.py`) to use the `google-genai` SDK with `gemini-3.5-flash-lite` on Google AI Studio's free tier. Because Temporal cleanly separates workflow orchestration from activity execution, I preserved the exact JSON diagnosis schema, retry/non-retry error mapping, and tool-calling contracts while making the project completely free to run.

### Repository Changes Breakdown

| File / Directory | Status | Summary of Changes |
| :--- | :--- | :--- |
| `activities/llm_activities.py` | **Modified** | Replaced the `anthropic` client with `google-genai` (`client.aio`), configured `gemini-3.5-flash-lite` with native JSON output (`response_mime_type="application/json"`), and mapped HTTP status codes (`401`/`403` vs `429`/`5xx`) to Temporal retry rules. |
| `activities/chat_activities.py` | **Modified** | Adapted the interactive chat activity to Gemini's async `generate_content` API and converted the existing Kubernetes tool schemas into `types.Tool` function declarations while keeping the `ClaudeRequest` / `ClaudeResponse` adapter interface intact. |
| `worker.py` | **Modified** | Updated `preflight_checks()` to validate `GEMINI_API_KEY` instead of `ANTHROPIC_API_KEY`. |
| `requirements.txt` | **Modified** | Replaced `anthropic>=0.42.0` with `google-genai`. |
| `.env` | **Modified** | Replaced `ANTHROPIC_API_KEY` with `GEMINI_API_KEY`. |
| `workflows/` (`healer_workflow.py`, `conversation_workflow.py`) | **Unchanged** | Temporal workflow orchestration remained untouched due to strict decoupling between workflows and activities. |
| `activities/k8s_activities.py` | **Unchanged** | Kubernetes cluster scanning, pod inspection, and Deployment patching logic required no edits. *(Note: Test manifests were deployed as `kind: Deployment` so `execute_fix` can patch pod templates cleanly.)* |
| `models.py` | **Unchanged** | Shared dataclasses (`PodIssue`, `Diagnosis`, `HealResult`, `ClaudeRequest`, `ClaudeResponse`) worked out of the box. |
| `starter.py` & `cli.py` | **Unchanged** | Both Temporal client entrypoints only interact with workflows on `localhost:7233` and needed no LLM-specific edits. |

## Challenge Tasks

### Task 1: Understand AIOps and Production Guardrails (Module 4)
Before building production agents, understand the rules:

1. **What is AIOps?**
   - Using AI to automate IT operations: monitoring, diagnosis, remediation
   - Not replacing humans -- augmenting them with intelligent automation
   - The agent handles routine issues (image typos, resource limits) while escalating complex ones

2. **Production guardrails every AI agent needs:**

| Guardrail | Why | Example |
|-----------|-----|---------|
| **Human approval** | Agents should not make destructive changes without permission | "I found 3 broken pods. Here are the fixes. Approve?" |
| **Scope limits** | Agents should only operate in allowed namespaces/clusters | Cannot touch `kube-system` or production databases |
| **Audit trail** | Every action must be recorded | Temporal workflow history: every tool call, every decision |
| **Rollback capability** | Every fix must be reversible | Agent creates patches, not replacements |
| **Timeout and retry limits** | Agents must not loop forever | Max 3 retries per pod, timeout after 5 minutes |
| **Escalation path** | When the agent cannot fix it, alert a human | "config-app needs a ConfigMap I cannot create. Escalating." |

3. **Why durable execution (Temporal) matters:**
   - Without durability: if the agent crashes mid-diagnosis, you lose all progress and state
   - With Temporal: every step is recorded. If the worker crashes and restarts, Temporal replays completed steps from history and resumes
   - This is critical for agents that modify infrastructure -- you cannot afford partial fixes

4. **When to use AI agents vs traditional automation:**

| Use AI Agents When | Use Traditional Automation When |
|--------------------|---------------------------------|
| Problem requires reasoning (diagnose unknown errors) | Problem has a known, fixed solution |
| Multiple possible causes and fixes | One cause, one fix (if X then Y) |
| Natural language output helps humans | No human in the loop |
| Examples: troubleshooting, root cause analysis | Examples: scaling, restarts, deploys |

---

### Task 2: Set Up KubeHealer
KubeHealer lives in a separate repository. Clone it:

```bash
git clone https://github.com/TrainWithShubham/kubehealer.git
cd kubehealer
```

**Prerequisites:**
- Docker (for Temporal)
- Kind (for Kubernetes cluster)
- Python 3.10+
- An Gemini API key

![Task-2](./images/task-2.jpg)
 I 
**Start the infrastructure:**

1. Create a Kind cluster:
```bash
kind create cluster --name kubehealer-demo
```

2. Start Temporal (durable execution engine):
```bash
temporal server start-dev
```
This runs Temporal locally. The UI is available at `http://localhost:8233`.

![Task-2](./images/task-2.1.jpg)


3. Set up the Python environment:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

4. Set your Gemini API Key:
```bash
export GEMINI_API_KEY="your-api-key-here"
```
Or add key in the `.env` file

---

### Task 3: Deploy Broken Applications
KubeHealer needs something to fix. Deploy three intentionally broken applications:

**App 1 -- Image typo (fixable by the agent):**
```bash
kubectl apply -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web-app
  namespace: default
spec:
  replicas: 1
  selector:
    matchLabels:
      app: web-app
  template:
    metadata:
      labels:
        app: web-app
    spec:
      containers:
      - name: web
        image: ngnix:latest
        ports:
        - containerPort: 80
EOF
```

The image is `ngnix` (typo) instead of `nginx`. This causes `ImagePullBackOff`.

**App 2 -- OOM crash (fixable by the agent):**
```bash
kubectl apply -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: memory-app
  namespace: default
spec:
  replicas: 1
  selector:
    matchLabels:
      app: memory-app
  template:
    metadata:
      labels:
        app: memory-app
    spec:
      containers:
      - name: app
        image: nginx:alpine
        resources:
          limits:
            memory: "10Mi"
        command: ["sh", "-c", "dd if=/dev/zero of=/dev/shm/bigfile bs=1M count=50"]
EOF
```

**App 3 -- Missing ConfigMap (NOT fixable by the agent):**
```bash
kubectl apply -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: config-app
  namespace: default
spec:
  replicas: 1
  selector:
    matchLabels:
      app: config-app
  template:
    metadata:
      labels:
        app: config-app
    spec:
      containers:
      - name: app
        image: nginx:alpine
        envFrom:
        - configMapRef:
            name: app-config
EOF
```

This references a ConfigMap that does not exist. The agent can diagnose this but should escalate it -- creating arbitrary ConfigMaps requires human decision.

### Troubleshooting & Errors Resolved

1. **`404 Not Found` on Standalone Pods (`deployments.apps "memory-app" not found`)**
   * **Symptom:** `worker.py` threw `kubernetes.client.exceptions.NotFoundException: (404)` when `execute_fix` attempted to patch `memory-app`.
   * **Root Cause:** The test workloads were initially created as standalone `Pod` manifests (`kind: Pod`). Because Kubernetes pod specs (`resources.limits.memory`, `image`) cannot be patched in place, KubeHealer's `execute_fix` activity looks up and patches the parent `Deployment`—which did not exist for bare pods.
   * **Fix:** Replaced the standalone `Pod` manifests with `Deployment` manifests (`kind: Deployment`) and terminated the stale Temporal workflow run (`temporal workflow terminate`) so KubeHealer could patch the Deployment pod templates cleanly.

2. **`memory-app` Not Entering `OOMKilled` / `CrashLoopBackOff`**
   * **Symptom:** Running `sleep 3600` under a `1Mi` memory limit did not reliably trigger `OOMKilled` for the demo.
   * **Fix:** Updated the `memory-app` Deployment command to allocate 50 MB into `/dev/shm` (`dd if=/dev/zero of=/dev/shm/bigfile bs=1M count=50`) against a `10Mi` memory limit, deterministically triggering `OOMKilled` → `CrashLoopBackOff` so KubeHealer could diagnose and patch the memory limit to `128Mi`.

Check all three are broken:
```bash
kubectl get pods
```

```
NAME         READY   STATUS              RESTARTS
web-app      0/1     ImagePullBackOff    0
memory-app   0/1     CrashLoopBackOff    3
config-app   0/1     CreateContainerConfigError   0
```
![Task-3](./images/broken-pods.jpg)

**Verification:** All three Deployments appear under deployment.apps/, and their managed Pods show the expected error states (ErrImagePull/ImagePullBackOff, OOMKilled/CrashLoopBackOff, and CreateContainerConfigError).

---

### Task 4: Run KubeHealer
Start the Temporal worker (the agent):
```bash
python3 worker.py
```

In another terminal, trigger a healing run:
```bash
python3 starter.py
```

**Watch the agent work.** It will:

1. **Scan** -- list all pods, identify broken ones
2. **Diagnose** -- for each broken pod, call `kubectl describe`, read events, send to Gemini
3. **Propose fixes:**
   - `web-app`: "Image typo. Fix: change `ngnix:latest` to `nginx:latest`"
   - `memory-app`: "OOMKilled. Fix: increase memory limit 128Mi"
   - `config-app`: "Missing ConfigMap `app-config`. Cannot fix automatically -- requires manual ConfigMap creation"
4. **Ask for approval** -- presents all fixes and waits for human input

> **Note on Approval Prompt:** When running `starter.py`, the agent did not pause to ask for interactive approval (`Approve all fixes? [yes/no]:`) because `auto_approve=True` is hardcoded in `starter.py` (`HealerInput(namespace=args.namespace, auto_approve=True)`). Because auto-approval is enabled by default in the starter script, KubeHealer immediately applied the fixes after diagnosis rather than waiting for manual `approve_pod` signals.

In the terminal, you will see:
```
Found 3 broken pods.

Proposed fixes:
1. web-app: Fix image typo (ngnix -> nginx)
2. memory-app: Increase memory limit (10Mi -> 128Mi)
3. config-app: CANNOT FIX - needs manual ConfigMap creation

Approve all fixes? [yes/no]:
```

Type `yes`. The agent:
- Patches `web-app` with the correct image
- Patches `memory-app` with increased memory
- Skips `config-app` and reports it needs human attention

Verify:
```bash
kubectl get pods
```

`web-app` and `memory-app` should now be Running. `config-app` still broken (as expected).

![Task-4](./images/task-4.jpg)

### Result Analysis: Why `web-app` is running but `memory-app` is still crashing

After the KubeHealer agent ran, `web-app` is `Running`, but `memory-app` still shows `CrashLoopBackOff`. 

Here is why:

1. **`web-app`:** The AI patched the image typo to `nginx:latest`. Kubernetes pulled the new image and the pod became healthy.
2. **`memory-app`:** The AI patched the memory limit to `128Mi`. However, Kubernetes does not update running pods in place. It creates a **new pod** with the fix and terminates the old one. The screenshot shows the old pod still winding down in its crash loop.

**Key Takeaway:** The AI Agent successfully found the root causes and applied the fixes to the Deployment manifests. The transient crash loop is just Kubernetes performing a standard rolling update.

---

### Task 5: Test Crash Recovery (Temporal Durability)
This is the production-grade feature. Temporal makes the agent crash-resistant.

**Redeploy the broken apps:**
```bash
# Delete the current pods (the Deployments remain intact and will recreate them)
kubectl delete pods -l 'app in (web-app,memory-app,config-app)'

# Re-apply the broken manifests from Task 3
```

Start the worker and trigger a healing run:
```bash
python3 worker.py &
python3 starter.py
```

**While the agent is diagnosing (before it asks for approval), kill the worker:**
```bash
# Press Ctrl+C or kill the worker process
kill %1
```

The agent is dead mid-diagnosis. Without Temporal, all progress is lost. With Temporal:

**Restart the worker:**
```bash
python3 worker.py
```

Watch what happens. Temporal replays the completed activities (scan, diagnose) from its event history and resumes the workflow exactly where it was interrupted. The agent continues with the approval prompt as if nothing happened.

![Task-5](./images/task-5-1.jpg)

![Task-5](./images/task-5-2.jpg)

![Task-5](./images/task-5.jpg)

### Note on Task 5 Execution

* **Testing Crash Recovery:** I set `auto_approve=False` in `starter.py` so the agent would pause for approval instead of healing the pods right away. When I stopped (`^C`) and restarted `worker.py`, Temporal replayed the history and resumed right at the approval step.
* **Why `starter.py` Stayed Waiting:** When I sent approval signals via the CLI, I used the short Deployment names (`memory-app`, `web-app`) instead of the full pod names with random hashes (like `memory-app-794d8499cf-7prnt`). Because the names didn't match, the workflow stayed paused until I closed it with `temporal workflow terminate`.

**View the workflow in the Temporal UI:**
Open `http://localhost:8233` and click on the running workflow. You will see:
- Every activity execution (scan, diagnose, fix)
- Input and output of each step
- The crash and recovery point
- Total execution timeline

This is the audit trail. Every Gemini call, every kubectl command, every fix -- all recorded automatically.

![Temporal UI](./images/temporal-ui.jpg)

---

### Task 6: Reflect on the Agentic AI Journey
Map the 3-day progression:

| Day | Module | What You Built | Pattern |
|-----|--------|---------------|---------|
| 87 | 0-2 | Docker Error Explainer + Docker Agent | Basic LLM -> ReAct Agent |
| 88 | 3, 6 | Multi-tool Agent + MCP Server + CI/CD Analyzer | Multi-domain tools, MCP protocol |
| 89 | 4-5 | KubeHealer -- production self-healing agent | Temporal durability, human approval, guardrails |

**The evolution:**
```
Day 87: LLM explains errors (passive)
   |
Day 88: Agent diagnoses across Docker/K8s/CI (autonomous investigation)
   |
Day 89: Agent diagnoses AND fixes with approval (autonomous action)
```

**Key principles for production AI agents:**
1. **Tools are just CLI wrappers** -- any command you run can become a tool
2. **The ReAct pattern is universal** -- works for any domain
3. **MCP standardizes tool access** -- write once, use everywhere
4. **Guardrails are not optional** -- approval, scope limits, audit trails
5. **Durability matters** -- Temporal prevents lost state during infrastructure changes
6. **Know when NOT to use AI** -- simple if/then automation is better for known problems

**Where this connects to the rest of the challenge:**

| Day | Connection to Agentic AI |
|-----|-------------------------|
| 29-37 (Docker) | Docker tools in Module 2 wrap the same commands you learned |
| 40-49 (GitHub Actions) | CI/CD Analyzer in Module 6 diagnoses the pipelines you built |
| 50-67 (Kubernetes) | Kubernetes tools in Module 3 and KubeHealer use kubectl |
| 73-77 (Observability) | Agents could query Prometheus/Loki for metric-based diagnosis |
| 84-86 (ArgoCD) | An agent could trigger ArgoCD syncs or rollbacks |

**Clean up:**
```bash
kind delete cluster --name kubehealer-demo
# Stop Temporal (Ctrl+C the server)
deactivate
```



