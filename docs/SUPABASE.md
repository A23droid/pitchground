# Supabase on Render

The live API uses the Supabase Free project in Singapore. Account and session
data live in the private `pitchground` schema. Recordings live in the private
`attempt-media` bucket. Pitchground handles email authentication in FastAPI.
The frontend only needs `NEXT_PUBLIC_API_URL` for the API connection.

## Database

Use the session pooler on port 5432 with TLS. Set Render's `DATABASE_URL` using
the dedicated `pitchground_api` login and the project-specific pooler host.
Keep the password in Render. The role has usage and create privileges on
`pitchground`, with its search path set to that schema. Keep the schema out
of the Data API and deny access to `anon` and `authenticated`.

The API startup command runs `alembic upgrade head`. Check the current revision
with `select version_num from pitchground.alembic_version`. The deployed
revision is `003_arbitrary_topics`.

## Private recordings

Set `STORAGE_BACKEND=supabase`, `SUPABASE_URL` to the project HTTPS origin,
`MAX_AUDIO_UPLOAD_MB=16` and `MAX_VIDEO_UPLOAD_MB=48` on Render. The bucket
allows audio and video with a 48 MiB object limit. Its public access is off.

The [media function](../supabase/functions/pitchground-media/index.ts) verifies
a dedicated Render bearer token before issuing a signed URL for one object.
It uses Supabase's built-in server credentials inside the function. Only the
opaque object path is stored in the app database. The API downloads a temporary
copy for submission to SageMaker, then removes the copy. The S3 job lifecycle
is independent of the permanent Supabase recording.

To rotate the token, generate 32 random bytes, encode as 64 lowercase hex
characters and save this string as `PITCHGROUND_MEDIA_TOKEN` only on Render.
Set the SHA-256 hex digest of that string (no newline) as the function's
`PITCHGROUND_MEDIA_TOKEN_SHA256` secret or substitute the digest for
`__MEDIA_TOKEN_DIGEST__` at deployment. The current function uses the latter
method. Its own authorization check replaces gateway JWT verification.
Never put either service credentials or signed URLs in browser settings.

## Deployment

The Render service builds from `backend/` at GitHub revision `62ac914`.
Until the storage changes reach the remote, Render applies the reviewed
`PITCHGROUND_STORAGE_PATCH` during the build after verifying its SHA-256
checksum. The command skips this patch when the repository includes
`app/storage/supabase.py`. Once the full changes are available on the remote,
the normal build command is `pip install -r requirements-api.txt` and the
patch variable can be removed. See [SageMaker setup](SAGEMAKER_DEPLOY.md).

The Vercel production deployment uses files from `frontend/` directly. Deploy
again when frontend source or public build variables change. The sign-in page
offers email, Google and guest practice. Set `DEMO_AUTH=1` on Render to enable
guest sessions. Register the exact HTTPS URL formed by appending
`/auth/google/callback` to `BACKEND_URL` on the Google web client.

Verify the public API with `GET /health`, then test signup, login, a recording,
and the completed profile. Verify that the object is private, the matching
attempt has a validated transcript, and SageMaker returns to zero after idle.
