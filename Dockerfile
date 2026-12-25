# Official Apify Python 3.12 base image
FROM apify/actor-python:3.12

# Install dependencies first for Docker layer caching
COPY requirements.txt ./
RUN echo "Python version:" \
 && python --version \
 && echo "Installing dependencies:" \
 && pip install --no-cache-dir -r requirements.txt

# Copy Actor source code
COPY . ./

# Run the Actor
CMD ["python3", "-m", "src"]
