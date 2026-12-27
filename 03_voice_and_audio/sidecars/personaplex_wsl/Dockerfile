# Opt-in PersonaPlex 7B WSL2/GPU container (NOT started by default).
# Requires NVIDIA Container Toolkit and >=16 GB VRAM (or --cpu-offload on 6 GB RTX 3050).
# SpriteAssistant calls OllamaAdapter.unload() (keep_alive=0) before activating this sidecar.
FROM python:3.11-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
RUN pip install --no-cache-dir --upgrade pip
CMD ["python", "-c", "print('PersonaPlex sidecar placeholder: mount weights and vendor repo when enabled')"]
