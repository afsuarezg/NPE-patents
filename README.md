# USPTO Patent Lookup Backend

A Python (FastAPI) backend that queries the **USPTO Open Data Portal API** to retrieve patent application metadata.

## Setup

### 1. Get a USPTO API Key

1. Create an account at [https://data.uspto.gov/](https://data.uspto.gov/)
2. Verify your identity via **ID.me**
3. Copy your API key from the portal dashboard

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure the API Key

Copy the example env file and fill in your key:

```bash
cp .env.example .env
```

Edit `.env`:

```
USPTO_API_KEY=your_actual_api_key_here
```

### 4. Run the Server

```bash
uvicorn app:app --reload
```

The server starts at **http://127.0.0.1:8000**. Interactive API docs are available at **http://127.0.0.1:8000/docs**.

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health / readiness check |
| `GET` | `/patent/{application_number}` | Look up a single patent application |
| `POST` | `/patents/batch` | Look up multiple applications at once |
| `POST` | `/patents/search` | Search by Lucene-style query |

### Examples

**Single lookup:**

```bash
curl http://127.0.0.1:8000/patent/14412875
```

**Batch lookup:**

```bash
curl -X POST http://127.0.0.1:8000/patents/batch \
  -H "Content-Type: application/json" \
  -d '{"application_numbers": ["14412875", "16123456"]}'
```

**Search:**

```bash
curl -X POST http://127.0.0.1:8000/patents/search \
  -H "Content-Type: application/json" \
  -d '{"query": "applicationMetaData.inventionTitle:Quantum", "rows": 5}'
```

## Project Structure

```
.
├── app.py              # FastAPI server with endpoints
├── uspto_client.py     # USPTO API client (requests-based)
├── .env                # Your API key (not committed)
├── .env.example        # Template for .env
├── requirements.txt    # Python dependencies
└── README.md           # This file
```

## Rate Limits

The USPTO ODP API enforces rate limits (~45-60 requests/minute depending on your tier). The client automatically adds a **1.5 s delay** between consecutive requests in batch mode. If you still hit `429 Too Many Requests`, increase the delay:

```python
client = USPTOClient(api_key="...", delay=2.0)
```
