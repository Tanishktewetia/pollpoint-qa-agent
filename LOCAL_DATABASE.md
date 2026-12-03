# Local-first database workflow

The app defaults to a local Supabase stack (PostgreSQL + local Supabase API) so its existing PostgREST RPC and Realtime integration keeps working without the hosted project. Start the app with the PollPoint QA Agent desktop icon; the launcher starts the local stack first, using the pinned CLI in `tools/` and only the services the app needs (database, gateway, REST, Realtime, auth). The local database is persisted in Docker volumes.

The first local setup imported the current application schema and data from the private full backup `.local-supabase-backup.dump`. To apply future SQL changes, add a timestamped migration under `supabase/migrations/`. The launcher applies new migrations on the next start; to apply one by hand run `tools\node_modules\@supabase\cli-windows-x64\bin\supabase.exe migration up`.

To reconnect this app to the hosted Supabase project later, change `DATABASE_MODE=local` to `DATABASE_MODE=supabase` in `.env`. The `.env.supabase` file keeps the hosted API URL and API key locally and is git-ignored. Switch back by restoring `DATABASE_MODE=local`. This changes only where the app connects; it does not delete or modify the hosted project.

Quitting the app from the tray stops the database too. To stop only the database by hand, run the pinned CLI with `stop`.

The archive `.local-supabase-backup.dump` is a complete private PostgreSQL backup and is excluded from Git. The live local app schema/data are the three application tables: `survey_accounts` (3 rows), `survey_knowledge_base` (280 rows), and `run_logs` (68 rows), verified against the hosted source after import. Supabase-managed internal schemas (Auth/Realtime/Storage/Vault metadata) are initialized by the local Supabase stack rather than overwritten from the hosted project's internal tables.
