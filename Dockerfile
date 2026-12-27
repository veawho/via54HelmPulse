FROM python:3.12-slim
WORKDIR /app
COPY . .
EXPOSE 8103 8105
CMD ["python", "pulse_ctl.py", "--host", "0.0.0.0", "--data-dir", "/data"]
