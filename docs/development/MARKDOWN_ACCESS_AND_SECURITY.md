# Project Markdown Access — Source of Truth and Security

The project design and component instructions are **physical Markdown files inside the Git repository**, under `docs/`, plus the root handover and `AGENTS.md`. They are not ChatGPT memory and do not automatically appear in every new conversation without the repository, uploaded files or connected repository access.

The **Admin UI → Project documents** page can list and read these files through the local-only FastAPI bootstrap. The API returns the exact Markdown source, never edits it, and applies an allowlist. Paths outside approved `.md` catalog records return 404. The UI uses `textContent`/DOM text rendering, not unsanitized HTML evaluation.

The browser is only for **local development**. It is disabled by default (`GEONEX_UI_PREVIEW_ENABLED` must be explicitly `1`), and only accepts loopback clients. A future secure production documentation module requires real administrator login, backend policy enforcement, an audit trail and a curated permitted-document subset. Do not expose internal architectural/security documents to customer accounts.

## To let each ChatGPT Project chat read the same Markdown

1. Merge this repo overlay into `main`.
2. Connect the current GitHub repository when available, or attach the latest ZIP/Markdown files to the new chat or Project knowledge.
3. Each developer begins with `AGENTS.md`, `DEVELOPMENT_HANDOVER_2026-12-07.md`, `docs/development/CONCURRENT_DEVELOPMENT_READY.md`, and `docs/components/Cx_DEV_START.md`.
4. The latest reviewed `main` branch is authoritative for file paths and actual implementation, while the decision baseline protects frozen research scope.

**No backend in this starter automatically uploads repository Markdown to ChatGPT Project knowledge or modifies your hosted GitHub repository.**
