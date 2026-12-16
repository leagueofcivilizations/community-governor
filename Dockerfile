FROM --platform=linux/amd64 python:3.12-slim
WORKDIR /app
COPY LICENSE README.md ranked.py /app/
COPY governor /app/governor
USER 65532:65532
ENTRYPOINT ["python", "-u", "/app/ranked.py"]
