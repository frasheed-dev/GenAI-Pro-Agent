# Deploying GenAI Pro Agent on GCP Cloud Run Jobs

This guide deploys the containerized agent as a serverless **GCP Cloud Run Job** triggered by **Cloud Scheduler**, backed by **Google Cloud Storage** (`STATE_BACKEND=gcs`), **Secret Manager**, and **Cloud Trace** (`OTEL_EXPORTER=gcp`).

> **Cost profile:** At 3 runs/day (~30–60 s each, 1 vCPU / 1 GiB), execution falls well inside the GCP Cloud Run + Cloud Scheduler + GCS Always Free quotas (**€0/month**).
>
> **No local `gcloud` required:** Open **[GCP Cloud Shell](https://shell.cloud.google.com/)** (`gcloud`, `sed`, and `git` are pre-installed), clone the repo (`git clone https://github.com/frasheed-dev/GenAI-Pro-Agent.git && cd GenAI-Pro-Agent`), and run every command below directly from Cloud Shell.

---

## 1. Prerequisites & Variables

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="europe-west3"
export BUCKET="${PROJECT_ID}-genai-pro-state"
export SA_NAME="genai-pro-runner"
export SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/genai-pro/agent:latest"

gcloud config set project "${PROJECT_ID}"
```

Enable required APIs:

```bash
gcloud services enable \
  run.googleapis.com \
  cloudscheduler.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  secretmanager.googleapis.com \
  storage.googleapis.com \
  cloudtrace.googleapis.com
```

---

## 2. State Bucket & Least-Privilege Service Account

```bash
# Create bucket for articles_state.json and seed with current state
gcloud storage buckets create "gs://${BUCKET}" --location="${REGION}" --uniform-bucket-level-access
gcloud storage cp data/articles_state.json "gs://${BUCKET}/articles_state.json"

# Create dedicated runtime service account
gcloud iam service-accounts create "${SA_NAME}" --display-name="GenAI Pro Agent Runner"

# Grant least-privilege IAM roles (GCS object R/W, Secret Manager read, Cloud Trace write)
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/storage.objectUser"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/cloudtrace.agent"
```

---

## 3. Store Secrets in Secret Manager

```bash
for NAME in GEMINI_API_KEY GROQ_API_KEY HF_TOKEN MAKE_WEBHOOK_URL IMGBB_API_KEY; do
  gcloud secrets create "${NAME}" --replication-policy="automatic" 2>/dev/null || true
  gcloud secrets add-iam-policy-binding "${NAME}" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor"
done

# Add secret values (avoid shell history by reading from stdin or files)
printf '%s' "$GEMINI_API_KEY"   | gcloud secrets versions add GEMINI_API_KEY --data-file=-
printf '%s' "$GROQ_API_KEY"     | gcloud secrets versions add GROQ_API_KEY --data-file=-
printf '%s' "$HF_TOKEN"         | gcloud secrets versions add HF_TOKEN --data-file=-
printf '%s' "$MAKE_WEBHOOK_URL" | gcloud secrets versions add MAKE_WEBHOOK_URL --data-file=-
printf '%s' "$IMGBB_API_KEY"    | gcloud secrets versions add IMGBB_API_KEY --data-file=-
```

---

## 4. Build & Push Container Image

```bash
gcloud artifacts repositories create genai-pro \
  --repository-format=docker \
  --location="${REGION}" 2>/dev/null || true

gcloud builds submit --tag "${IMAGE}" .
```

---

## 5. Deploy Cloud Run Job & Schedule

Replace `YOUR_GCP_PROJECT_ID` in `deploy/cloudrun-job.yaml` (or render via `sed`) and deploy:

```bash
sed "s/YOUR_GCP_PROJECT_ID/${PROJECT_ID}/g" deploy/cloudrun-job.yaml > /tmp/cloudrun-job.rendered.yaml
gcloud run jobs replace /tmp/cloudrun-job.rendered.yaml --region="${REGION}"

# Safe dry-run smoke test first (verifies GCS state, Groq/LLM & Cloud Trace without social posts)
gcloud run jobs execute genai-pro-agent --region="${REGION}" --update-env-vars=AUTONOMOUS_MODE=false --wait

# Optional: full live execution once verified
# gcloud run jobs execute genai-pro-agent --region="${REGION}" --wait
```

Create a Cloud Scheduler trigger (00:00, 10:00, 20:00 UTC):

```bash
gcloud run jobs add-iam-policy-binding genai-pro-agent \
  --region="${REGION}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/run.invoker"

gcloud scheduler jobs create http genai-pro-agent-schedule \
  --location="${REGION}" \
  --schedule="0 0,10,20 * * *" \
  --time-zone="UTC" \
  --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/genai-pro-agent:run" \
  --http-method=POST \
  --oauth-service-account-email="${SA_EMAIL}"
```

---

## 6. Observability (Cloud Trace / Arize Phoenix)

- **GCP Cloud Trace:** Enabled automatically via `OTEL_EXPORTER=gcp` in `cloudrun-job.yaml`. Inspect spans (`pipeline.run`, `pipeline.fetch`, `pipeline.curate`, `llm.generate`, `pipeline.visual`, `pipeline.publish`) in **GCP Console → Trace → Trace Explorer**.
- **Arize Phoenix / Local OTLP:** Set `OTEL_EXPORTER=otlp` and `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:6006/v1/traces` locally.
