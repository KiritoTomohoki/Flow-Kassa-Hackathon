# Public jury demo. Secrets come only from the hosting environment, never from the image.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    FLOW_PUBLIC=1 FLOW_HOST=0.0.0.0 FLOW_OPEN=0 \
    FLOW_DB=/data/flow.sqlite FLOW_PAYMENT_DB=/data/payments.sqlite
WORKDIR /app
COPY requirements.txt ./
COPY flow/payments/requirements.txt flow/payments/
COPY flow/agent/requirements.txt flow/agent/
RUN pip install --no-cache-dir -r requirements.txt -r flow/payments/requirements.txt -r flow/agent/requirements.txt
COPY . .
RUN mkdir -p /data && useradd -m flow && chown flow /data
USER flow
CMD ["python", "-m", "flow.launch"]
