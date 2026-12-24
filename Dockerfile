FROM ghcr.io/prefix-dev/pixi:0.81.0 AS build
WORKDIR /app
COPY pyproject.toml pixi.lock ./
RUN pixi install --locked --skip clinical-trial-patient-matching
COPY src src
COPY evaluations evaluations
RUN pixi install --locked
FROM ubuntu:24.04
WORKDIR /app
COPY --from=build /app /app
ENV PATH=/app/.pixi/envs/default/bin:$PATH PYTHONUNBUFFERED=1 HOME=/tmp HF_HOME=/cache SCREENING_DATA_DIR=/data
USER 10001:10001
CMD ["clinical-screening","serve","--host","0.0.0.0"]
