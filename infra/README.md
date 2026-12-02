# Azure infrastructure (as code, not deployed)

`main.bicep` describes a **pilot** deployment of exactly the code in this
repository: one small team, tens to hundreds of documents, no code changes.
It has not been deployed (as the brief asks) and was not compiled with the
Bicep CLI in my environment, so run `az bicep build -f infra/main.bicep`
first if you want to deploy it.

```
                Internet (HTTPS)
                       │
        ┌──────────────▼───────────────┐      Key Vault
        │ Container App  (1 replica)   │◄──── auth-password, session-secret
        │  ┌──────────┐  ┌──────────┐  │      (read with managed identity)
        │  │   api    │  │  worker  │  │
        │  └────┬─────┘  └────┬─────┘  │◄──── Container Registry
        └───────┼─────────────┼────────┘      (pulled with managed identity)
                └──── /data ──┘
                       │  Azure Files share (ZRS): SQLite DB + uploaded originals
                       ▼
                Log Analytics (stdout/stderr of both containers)
```

## Choices

| Choice | Why |
|---|---|
| **Azure Container Apps** (not AKS or App Service) | The app is already two containers from one image. Container Apps runs them with HTTPS ingress, revisions, health probes and restarts, and there is no cluster to run. App Service could host the API, but the worker would need a second app or a WebJob. AKS is too much to operate for one small app. |
| **API and worker as two containers in the same app** | Both must open the same SQLite file. Containers in one replica share a host, so file locks work between them. If the worker crashes, the platform restarts it and it picks up its leased job again (the same model as `restart: unless-stopped` in Docker Compose). |
| **Exactly one replica** (`min = max = 1`) | SQLite allows one writer, and the share is mounted with `nobrl`, so locks are only enforced inside one host. This is the honest limit of the pilot. See the scale-out path below. |
| **Azure Files (ZRS) mounted at `/data`** | Keeps the database and original files when revisions change or replicas restart. ZRS survives a zone outage. Share soft-delete protects against deleting the share by mistake. |
| **`SQLITE_JOURNAL_MODE=DELETE`** | WAL mode needs shared memory, which a network share cannot provide reliably. The lock-based rollback journal works on SMB. Publishing a version is a single short transaction, so readers wait at most a few milliseconds. |
| **Key Vault + user-assigned managed identity** | No secrets in the template, the image or app settings. The same identity pulls images from ACR, so there are no registry passwords (`adminUserEnabled: false`). |
| **Log Analytics** | Collects the structured logs from both containers (indexing times, retries, reclaimed jobs) with no extra code. |
| **No AI service by default** | The system needs no model. `llmBaseUrl` can point at an OpenAI-compatible endpoint (for example Azure OpenAI behind a compatible gateway) to switch on `ANSWERER=llm`. The support check stays in code either way. |

## Deploying (for reference)

```bash
az group create -n rg-docqa -l australiaeast
# 1. The registry has to exist before the image can be pushed
az deployment group create -g rg-docqa -f infra/main.bicep \
   -p authPassword="$DOCQA_AUTH_PASSWORD" sessionSecret="$(openssl rand -hex 32)"
# 2. Build the image in Azure (no local Docker needed), then restart the revision
az acr build -r <registryLoginServer> -t docqa:latest .
```

The first deployment creates the app before the image exists, so its first
revision fails until step 2 has pushed the image. A pipeline would push the
image first and pass a real `imageTag`.

## Scale-out path (what changes beyond the pilot)

The code keeps the expensive decisions behind small interfaces, so scaling out
swaps adapters rather than rewriting the app:

1. **Database:** move to Azure Database for PostgreSQL Flexible Server.
   Chunks get a `tsvector` column with a GIN index, or `pgvector` for semantic
   search. Version publishing stays one transaction. This adds a third
   `Retriever` implementation next to `fts5` and `bm25`.
2. **Queue:** keep the jobs table, which already supports leasing with
   `FOR UPDATE SKIP LOCKED` in Postgres, or move jobs to Azure Service Bus with
   peek-lock. Both give the same "a crash never loses work" guarantee.
3. **Files:** store originals in Blob Storage (content-addressed names already
   fit), with private endpoints.
4. **Compute:** split the API and the worker into two Container Apps. The API
   scales on HTTP concurrency. The worker scales on queue length with a KEDA
   rule, and scales to zero when idle.
5. **Network and identity:** add a VNet-integrated environment, private
   endpoints for Postgres, Storage and Key Vault, and Entra ID sign-in in
   place of the basic login.
