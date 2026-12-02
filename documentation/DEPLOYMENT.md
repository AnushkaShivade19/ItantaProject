# Deployment (free)

| Part | Service | Free-tier notes |
|---|---|---|
| Frontend | **Vercel** (Hobby) | Always on |
| API | **Render** (Free web service, Docker) | Sleeps after 15 min idle; first request takes ~1 min |
| Database | **Neon** (Free) | 0.5 GB; wakes in about a second |
| Model | **Groq** (free key) | ~200k tokens per model per day, shared by everyone using the site |

None of these needs a card for the free plans at the time of writing; check each pricing page.

## 1. Database — Neon

1. Create a project at [neon.tech](https://neon.tech).
2. Copy the **connection string** (`postgresql://…neon.tech/neondb?sslmode=require`). Paste it as-is — the backend picks the right driver.

Tables are created on first start.

## 2. API — Render

1. [render.com](https://render.com) → **New → Blueprint** → select this repository. Render reads [`render.yaml`](../render.yaml): a free Docker service built from `backend/`, health check `/api/health`.
2. Fill in the three prompted variables:

   | Key | Value |
   |---|---|
   | `GROQ_API_KEY` | your Groq key |
   | `DATABASE_URL` | the Neon string |
   | `CORS_ORIGINS` | your Vercel URL (step 3). Use `*` until you have it |

3. Deploy, then open `https://<service>.onrender.com/api/health` — expect `"status":"ok"` and `"dialect":"postgresql"`.

## 3. Frontend — Vercel

1. [vercel.com](https://vercel.com) → **Add New → Project** → import this repository.
2. **Root Directory:** `frontend`. Framework, build command (`yarn build`) and output (`build`) are detected.
3. **Environment variable** — type **Config** (not Secret), all environments:

   | Key | Value |
   |---|---|
   | `REACT_APP_BACKEND_URL` | `https://<service>.onrender.com` |

4. Deploy. Then set Render's `CORS_ORIGINS` to the exact Vercel URL.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "Backend offline" on the site | `REACT_APP_BACKEND_URL` missing from the build | Key must start with `REACT_APP_`, be enabled for **Production**, type **Config**; then **Redeploy without build cache** — the value is compiled in |
| Browser console: CORS error | `CORS_ORIGINS` doesn't match exactly | Exact URL, `https://`, **no trailing `/`**; comma-separate several |
| Render log: `Connection refused 127.0.0.1:5432` | `DATABASE_URL` is the local address | Use the Neon string |
| Render log: `No module named 'psycopg2'` | Old backend version | Redeploy the latest commit (URLs are normalised now) |
| Old UI after deploy | Vercel builds a different branch | **Settings → Git → Production Branch** |
| First request very slow | Render free tier was asleep | Open `/api/health` a minute before demoing |
| "Daily free-tier quota exhausted" | Groq limit reached | Wait for the 24-hour window, or add a model/provider in `config.yaml` |

## Self-hosted alternative

On any machine with Docker:

```bash
echo POSTGRES_PASSWORD=choose_a_password > .env
echo GROQ_API_KEY=your_key > backend/.env
docker compose up -d --build        # PostgreSQL + API (:8000) + dashboard (:3000)
```

## Before sharing the link

The site has no login: anyone with the URL can start runs on your Groq quota, and generated code runs on the server. Share it privately, or put authentication in front of it.
