# Hindsight with hs-decide-1-flash on your own hardware

Runs Hindsight together with its decision model,
[`hs-decide-1-flash`](https://huggingface.co/hindsight-ai/hs-decide-1-flash), served from the
`images.hindsight.ai/hs-decide-1-flash` image. Embeddings and reranking use Hindsight's own open
models, [`hs-embed-1`](https://huggingface.co/hindsight-ai/hs-embed-1) and
[`hs-rerank-1`](https://huggingface.co/hindsight-ai/hs-rerank-1), inside the API process. Only the
LLM still needs a provider and key.

| Service     | Image                                            | What it runs                              |
| ----------- | ------------------------------------------------ | ----------------------------------------- |
| `hs-decide` | `images.hindsight.ai/hs-decide-1-flash:1127`     | vLLM with the model's serving plugin      |
| `hindsight` | `images.hindsight.ai/hindsight:latest`           | API + control plane, hs-embed-1/hs-rerank-1 |

## Quick start

With an NVIDIA GPU (driver and [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) installed):

```bash
export HINDSIGHT_API_LLM_API_KEY=sk-xxx
docker compose -f docker/docker-compose/hs-decide/docker-compose.yaml up
```

Without a GPU, use [Hindsight Inference](https://inference.hindsight.ai) instead: on CPU a
request takes minutes.

- API: http://localhost:8888
- Control Plane: http://localhost:9999
- Decision model: http://localhost:8000 (key: `$HS_DECIDE_API_KEY`, default `hs-decide-local`)

`hindsight` waits until the model reports healthy. The first start takes a few minutes while
vLLM loads and warms up the model.

On an Ada or Hopper GPU (L4, L40S, H100), add `"--quantization", "fp8_per_tensor"` to the
`hs-decide` command for about 22% more requests a second at the same ranking quality.

## Settings

| Variable                     | Default           | What it does                                  |
| ---------------------------- | ----------------- | --------------------------------------------- |
| `HS_DECIDE_VERSION`          | `1127`            | Model release to run (an image tag)           |
| `HS_DECIDE_API_KEY`          | `hs-decide-local` | Key the model server requires                 |
| `HINDSIGHT_VERSION`          | `latest`          | Hindsight image tag                           |
| `HINDSIGHT_API_LLM_PROVIDER` | `openai`          | LLM provider                                  |

## Why the image, and not `vllm serve`

vLLM has its own `/v1/systemone`. With plain `vllm serve`, the model's plugin is not loaded and that
built-in route answers instead: it refuses most of Hindsight's requests (at most 64 questions and
26 options) and asks the model in a format it was not trained on. The image starts the model with
the plugin's `hindsight-decision serve`, which loads it. Hindsight checks for the plugin on every
answer and logs an error naming the fix when it is missing.

The image is built from [`docker/hs-decide/Dockerfile`](../../hs-decide/Dockerfile) and versioned
by the model release, not by Hindsight: any Hindsight version works with any image tag.
