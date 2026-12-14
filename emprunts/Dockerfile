# 1. On part d'une image qui contient déjà Python
FROM python:3.12-slim

# 2. On travaille dans le dossier /app à l'intérieur de l'image
WORKDIR /app

# 3. On installe les bibliothèques (fastapi, uvicorn, sqlalchemy, pymysql, redis)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 4. On copie notre code
COPY main.py .

# 5. On indique que l'application écoute sur le port 8000
EXPOSE 8000

# 6. Commande lancée au démarrage du conteneur
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
