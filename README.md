# Watheeq AI

A web app for insurance claims with three portals: **Claimant**, **Claims Examiner**, and **Admin**. Built with Next.js, FastAPI, Firebase, and Authintica SMS for OTP.

## Do Not Commit

Anything downloadable or generated should **not** be committed. Run `npm install` and `pip install` after cloning. The `.gitignore` excludes:

- `node_modules/` (frontend dependencies)
- `venv/`, `.venv/` (Python virtual env)
- `.env`, `.env.local` (secrets)
- `.next/`, `dist/`, `build/` (build outputs)

## Prerequisites

- **Node.js** 18+ and npm
- **Python** 3.10+
- **Firebase** project ([console.firebase.google.com](https://console.firebase.google.com))
- **Authintica** account for SMS OTP ([authentica.sa](https://authentica.sa))
- **Cloudinary** account for file storage ([cloudinary.com](https://cloudinary.com))
- **Google Gemini API key** for AI claim analysis ([aistudio.google.com/apikey](https://aistudio.google.com/apikey))

## Project Structure

```
watheeq-ai/
├── frontend/     # Next.js + TypeScript + Tailwind
├── backend/      # FastAPI
├── firebase/     # Firestore rules and config
└── shared/       # Shared types and docs
```

## Getting Started

### 1. Clone and enter the repo

```bash
git clone <repo-url>
cd Watheeq-AI
```

### 2. Frontend setup

```bash
cd frontend
npm install
```

Create `frontend/.env.local` with your Firebase config:

```env
NEXT_PUBLIC_FIREBASE_API_KEY=
NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN=
NEXT_PUBLIC_FIREBASE_PROJECT_ID=
NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET=
NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID=
NEXT_PUBLIC_FIREBASE_APP_ID=
NEXT_PUBLIC_API_URL=http://localhost:8000
```

Run the dev server:

```bash
npm run dev
```

Frontend: [http://localhost:3000](http://localhost:3000)

### 3. Backend setup

```bash
cd backend
python -m venv venv
source venv/bin/activate   # On Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Create `backend/.env`:

```env
# Firebase Admin SDK (service account)
FIREBASE_PROJECT_ID=
FIREBASE_PRIVATE_KEY=
FIREBASE_CLIENT_EMAIL=

# Authentica SMS OTP
AUTHINTICA_API_KEY=
AUTHENTICA_BASE_URL=https://api.authentica.sa

# CORS — comma-separated allowed origins
CORS_ORIGINS_STR=http://localhost:3000

# Gmail SMTP (for approval/rejection emails)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your-email@gmail.com
SMTP_PASSWORD=your-app-password
EMAIL_FROM=your-email@gmail.com

# Public app URL (used in email links)
APP_URL=http://localhost:3000

# Cloudinary (file storage for policy PDFs and future documents)
CLOUDINARY_CLOUD_NAME=
CLOUDINARY_API_KEY=
CLOUDINARY_API_SECRET=

# Google Gemini (AI claim analysis — examiner workflow)
GEMINI_API_KEY=
LLM_MODEL=gemini-3.1-flash-lite-preview
# Optional tuning (defaults shown)
# LLM_TEMPERATURE=0.0   # keep at 0 so the same claim always gets the same decision
# LLM_MAX_TOKENS=8192
# MAX_PDF_SIZE_MB=20
```

> **Cloudinary setup**: Create an account at [cloudinary.com](https://cloudinary.com). Find your credentials in the Dashboard. In **Settings → Security**, enable **PDF and ZIP files delivery** otherwise PDF downloads will be blocked.

> **Gemini setup**: Get a key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey) and put it in `GEMINI_API_KEY`. The default model `gemini-3.1-flash-lite-preview` falls back automatically to `gemini-2.5-flash` → `gemini-2.5-flash-lite` → `gemini-2.0-flash-lite` if the primary is overloaded. Without a key the AI panel in the examiner UI will show an error but the rest of the app still works.

> **Gmail app password**: Go to Google Account → Security → 2-Step Verification → App passwords. Generate a password for "Mail" and use it as `SMTP_PASSWORD`. Do NOT use your regular Gmail password.

Run the API server:

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Backend: [http://localhost:8000](http://localhost:8000)

### 4. Firebase setup

1. Create a Firebase project and enable Auth and Firestore.
2. Add a web app and copy the config into `frontend/.env.local`.
3. For the backend, create a service account and download the JSON. Use its `project_id`, `private_key`, and `client_email` in `backend/.env`.
4. Deploy rules (optional): `firebase deploy --only firestore:rules` from the `firebase/` directory.

## Scripts

| Location   | Command        | Description              |
|-----------|----------------|--------------------------|
| frontend/ | `npm run dev`  | Start Next.js dev server |
| frontend/ | `npm run build`| Build for production     |
| frontend/ | `npm run start`| Run production build     |
| backend/  | `uvicorn app.main:app --reload` | Start FastAPI dev server |

## Environment Variables

| Variable | Location | Purpose |
|----------|----------|---------|
| `NEXT_PUBLIC_FIREBASE_*` | frontend/.env.local | Firebase client config |
| `NEXT_PUBLIC_API_URL` | frontend/.env.local | Backend API base URL |
| `FIREBASE_PROJECT_ID` | backend/.env | Firebase project ID |
| `FIREBASE_PRIVATE_KEY` | backend/.env | Service account private key |
| `FIREBASE_CLIENT_EMAIL` | backend/.env | Service account email |
| `AUTHINTICA_API_KEY` | backend/.env | Authintica SMS API key |
| `AUTHINTICA_API_URL` | backend/.env | Authintica API endpoint |
| `CLOUDINARY_CLOUD_NAME` | backend/.env | Cloudinary cloud name |
| `CLOUDINARY_API_KEY` | backend/.env | Cloudinary API key |
| `CLOUDINARY_API_SECRET` | backend/.env | Cloudinary API secret |
| `GEMINI_API_KEY` | backend/.env | Google Gemini key for AI claim analysis |
| `LLM_MODEL` | backend/.env | Primary Gemini model (default `gemini-3.1-flash-lite-preview`) |

## Docs

- [Architecture](shared/docs/architecture.md)
