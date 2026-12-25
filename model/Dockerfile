FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libssl3t64 libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY llama /opt/llama
COPY model.gguf /model.gguf
ENV LD_LIBRARY_PATH=/opt/llama
USER 10001
EXPOSE 8000
# "np 1" answers one question at a time. Thinking is off: it costs tokens, and the answer is one short JSON object.
CMD ["/opt/llama/llama-server", "-m", "/model.gguf", "--host", "0.0.0.0", "--port", "8000", \
     "-c", "8192", "-np", "1", "--cache-ram", "0", "--jinja", "--reasoning-budget", "0", "--no-webui"]
