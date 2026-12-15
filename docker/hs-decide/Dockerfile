# syntax=docker/dockerfile:1
#
# hs-decide-1-flash, Hindsight's decision model, served on vLLM with its serving plugin.
#
# The plugin and the weights both come from the model's Hugging Face repo at one release tag, so
# the image holds exactly one model and the plugin built for it. It is versioned by the model
# release (MODEL_REVISION), not by Hindsight. Built like Hindsight Inference's own model images:
# weights fetched in a throwaway stage, the plugin installed without touching vLLM's libraries.
#
# It runs `hindsight-decision serve`, never plain `vllm serve`: the launcher names the plugin in
# VLLM_PLUGINS (vLLM loads an endpoint plugin only then, and otherwise answers /v1/systemone with
# its own route) and reads the checkpoint's vLLM flags from its decision.json.
#
# Needs an NVIDIA GPU. vLLM's CPU build runs it too, but a request takes minutes there.
#
#   docker build -t hs-decide-1-flash docker/hs-decide
# Released by pushing a tag from this repo: models/hs-decide-1-flash/<hf tag> (release-hs-decide.yml).

# The vLLM version the plugin is tested on (the model card pins vllm==0.34.0).
ARG VLLM_IMAGE=vllm/vllm-openai:v0.34.0
# A tag of hindsight-ai/hs-decide-1-flash: one model release.
ARG MODEL_REVISION=1127

FROM python:3.12-slim AS download
RUN pip install --no-cache-dir "huggingface_hub>=1.0"
ARG MODEL_REVISION
RUN hf download hindsight-ai/hs-decide-1-flash --revision "$MODEL_REVISION" --local-dir /model \
      --exclude "assets/*" --exclude "*.md" --exclude ".gitattributes" \
 && rm -rf /model/.cache \
 && ls /model/*.safetensors /model/decision.json /model/serving/pyproject.toml >/dev/null

FROM ${VLLM_IMAGE}
ARG MODEL_REVISION
COPY --from=download /model /model
ENV HF_HUB_OFFLINE=1
# --no-deps: the plugin's dependencies are vLLM's own, and must stay the image's versions.
# The build then fails unless the command the entrypoint runs loads the plugin: the check that
# needs no GPU (CI runners have none). Without it in VLLM_PLUGINS, vLLM's own /v1/systemone answers.
RUN python3 -m pip install --no-cache-dir --no-deps /model/serving \
 && hindsight-decision serve /model --print-command | grep -q "^VLLM_PLUGINS=[^ ]*hindsight_decision.* serve /model .*--runner pooling"
LABEL io.hindsight.model="hindsight-ai/hs-decide-1-flash" io.hindsight.revision="${MODEL_REVISION}"

EXPOSE 8000
# --engine vllm: the launcher picks vLLM by itself only on CUDA, and this image is vLLM on any
# platform. Flags after the image name go to vllm serve, after the checkpoint's own, so they win.
# --max-num-seqs 16: Hindsight Inference measured throughput halving past ~16 calls at once.
ENTRYPOINT ["hindsight-decision", "serve", "/model", "--engine", "vllm", \
            "--served-model-name", "hs-decide-1-flash", "--host", "0.0.0.0", "--port", "8000", \
            "--max-num-seqs", "16"]
