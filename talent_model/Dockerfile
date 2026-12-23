# Change the Python version here if the ML team's package needs another one; TeamPulse itself is not affected.
FROM python:3.12-slim
WORKDIR /service
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home modeluser
COPY package/ /package/
RUN if ls /package/*.whl >/dev/null 2>&1; then pip install --no-cache-dir /package/*.whl; fi \
 && if [ -f /package/requirements.txt ]; then pip install --no-cache-dir -r /package/requirements.txt; fi
COPY app.py ./
USER modeluser
ENV PYTHONPATH=/package PYTHONUNBUFFERED=1
EXPOSE 9000
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "9000"]
