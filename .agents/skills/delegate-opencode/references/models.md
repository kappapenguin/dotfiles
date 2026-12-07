# Model Routing

| Role | Model | Notes |
| --- | --- | --- |
| Primary worker | `opencode-go/deepseek-v4.1-flash` | `t3:default`, `high` for harder/review work |
| Forbidden | `opencode-go/deepseek-v4-pro` | never use |
| Zero-cost backup | `opencode/deepseek-v4.1-flash-free` | when the paid pool is unavailable |
| Local backup | `llama_server` Gemma 4 | `hf.co/unsloth/gemma-4-26B-A4B-it-GGUF:UD-IQ4_XS`, `gemma4:31b`, `gemma4:12b` |
| Commander | `Orchestrator (Neon)` | architecture, security, visual QA, final gate |

Local `llama_server` models share GPU VRAM: run one at a time, never alongside a GPU-heavy build.
