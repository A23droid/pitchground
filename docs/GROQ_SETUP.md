# Groq with optional Gemini fallback

Set credentials only in `backend/.env`, then restart the backend. Do not paste credentials into frontend code, `NEXT_PUBLIC_*` variables, Git, or chat.

One shared credential is enough:

```dotenv
GROQ_API_KEY=
GROQ_BASE_URL=https://api.groq.com/openai/v1
GROQ_MODEL=openai/gpt-oss-120b
```

Optionally separate responsibilities:

| Variable | Responsibility |
| --- | --- |
| `GROQ_QUESTIONS_API_KEY` | Generate a question, rubric and illustrative answer |
| `GROQ_ANSWERS_API_KEY` | Review the recorded answer against that question |
| `GROQ_COACHING_API_KEY` | Generate diagnosis wording and targeted practice |
| `GROQ_DEBATE_API_KEY` | Generate the opposing debate turns |

An unset role key uses `GROQ_API_KEY`, then the legacy `OPENAI_API_KEY`. Optional `GROQ_QUESTIONS_MODEL`, `GROQ_ANSWERS_MODEL`, `GROQ_COACHING_MODEL` and `GROQ_DEBATE_MODEL` override `GROQ_MODEL`. Existing `OPENAI_BASE_URL`/`OPENAI_MODEL` deployments remain supported. Use one configuration scheme consistently; do not change a working legacy base URL independently of its key.

## Enable Gemini

1. Add `GEMINI_API_KEY` to the ignored `backend/.env` file for local use. Restart FastAPI after saving.
2. For production, add the same variable under **Render → pitchground-backend → Environment**. Deploy the updated backend with the variable set. Keep Groq configured as the primary provider.
3. Leave `GEMINI_MODEL` unset for [Gemini 3.5 Flash-Lite](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite), or set it to a compatible model ID available to your Google project. Only the key is required.

Use a [server-side key restricted to the Gemini API](https://ai.google.dev/gemini-api/docs/api-key). Keep credentials out of Vercel, frontend variables, URLs, screenshots, logs and example files. The backend uses a fixed Google HTTPS endpoint and sends the key in the `x-goog-api-key` header. Clear `GEMINI_API_KEY` and restart to disable fallback.

Groq runs first for question generation, translation, answer evaluation, diagnosis, coaching, challenges and debate. A missing key, HTTP failure, timeout, empty response, invalid JSON or failed task validation triggers one Gemini request. Only the task input goes to Gemini, which can include a learner's transcript, rubric, conversation history and measured signals. Raw audio and video stay out of the LLM requests. Gemini usage is subject to your Google project's quota and billing settings.

Each provider has its own cooldown. A Groq 429 skips further calls to the same primary model during its retry window. Groq is tried first again after the window. The app never rotates through other role credentials. Without Gemini, transient transport and server errors get one retry on the original credential. If both providers fail, the normal retry and saved-recording handling applies. A pressure round can reuse the learner's saved baseline question and rubric during an outage. No review scores are invented.

For SageMaker jobs, a worker supporting `defer_answer_review` measures the recording and returns the transcript. With Gemini enabled, Render grades the transcript and recovery segments. The job manifest contains no LLM credentials. Existing workers that predate the deferral flag need an updated image for this behavior.

`LLM_TIMEOUT_SECONDS` and `LLM_MAX_COMPLETION_TOKENS` configure provider requests. With Gemini enabled, the primary gets half the configured timeout and Gemini can use the remaining time. A failed analysis retains its uploaded recording and saved transcript. Use Retry analysis after resolving the provider issue. Local speech and vision models do not use Groq API keys.

## Spoken debate opponent

Opponent replies use the Groq debate role with optional Gemini fallback. `GROQ_DEBATE_API_KEY` and `GROQ_DEBATE_MODEL` can override the shared primary configuration. Replies are validated against the latest recorded argument and previous exchange.

## Sarvam opponent voice

The debate AI now generates text with Groq and reads it using server-side Sarvam TTS. Set `SARVAM_API_KEY` in `backend/.env`, then restart the backend. `SARVAM_TTS_MODEL` defaults to `bulbul:v3`; `SARVAM_TTS_SPEAKER` is optional and must match that model. The key never goes to the browser. No extra browser or operating-system language voice is required.

Authenticated `POST /v1/debate/speech` accepts the generated reply and practice language. The backend uses Sarvam's `language_code`, `api-subscription-key` header and WAV output, validates the audio, and returns only audio bytes. English, Hindi, Malayalam and mixed-script replies are supported. Provider failures remain visible without replacing the reply. Browser play/replay/stop controls use real audio playback events; replay reuses session-local audio. If autoplay is blocked, press **Play voice**.

Reference: [Sarvam REST text-to-speech](https://docs.sarvam.ai/api-reference/text-to-speech/convert).

Opponent language follows the latest recorded argument and audio-detected language on every turn. The session selector remains a practice setting; it does not force English onto Hindi speech. The counter endpoint returns the resolved `language`, used for both Sarvam autoplay and replay. Mixed-script replies mirror the argument's code-switching. A missing required Hindi/Malayalam script triggers one regeneration attempt, then a visible failure.

Impromptu and language diagnostic continue to use the **local interview ML pipeline** for transcription, word timing, pacing, waveform fillers and optional vision. Sarvam is used only at `/v1/debate/speech` for the AI opponent; these practice modes do not synthesize questions or feedback. Groq still generates questions, validates answer content, translates the equivalent English diagnostic prompt and writes evidence-based feedback in the recorded answer's language.
