# Miso speech

Send `POST` requests to `http://miso-tts.llm.svc.cluster.local:8000/v1/audio/speech` from inside the cluster. Use `Content-Type: application/json`.

For Mischief with Velvet, send these `instructions` with each request. Replace only `input` with the line to speak.

```json
{
  "model": "miso-tts",
  "language": "English",
  "instructions": "A grown woman around forty, speaking conversational American English in a low, lightly husky alto. Quiet confidence and dry wit. A velvety, rounded chest resonance, with a tender warmth beneath the textured tone. A tiny catch of laughter, clear words, relaxed pace and downward endings. She teases a close friend with a raised eyebrow and an affectionate smile, then slides easily back to business.",
  "input": "Hey, you.",
  "response_format": "wav"
}
```

VoiceDesign uses the description instead of a named `voice`. The server returns a complete 24 kHz WAV. Delivery can vary between requests.

## Memory on Layla

The Arc shares system RAM. The container memory limit does not cover all GPU allocations. Monitor `MemAvailable` in `/proc/meminfo` on Layla during startup and concurrent use. The server has no automatic host memory cutoff.

To stop inference without removing the cached model, set `spec.replicas` to `0` in `inferenceservice.yaml` through GitOps.
