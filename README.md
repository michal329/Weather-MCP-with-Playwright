# Weather MCP Agent

A command-line chat agent that answers weather questions by calling tools from two **Model Context Protocol (MCP)** servers. The host connects to both servers, gives Claude their tools, and runs the tool-use loop until Claude has an answer.

| Server | Data source | Tools |
|---|---|---|
| `weather_USA.py` | US National Weather Service REST API (`api.weather.gov`) | `get_alerts_in_USA(state)`, `get_forecast_in_USA(latitude, longitude)` |
| `weather_Israel.py` | weather2day.co.il, driven by **Playwright** in Chrome (no public API) | open the forecast page, type a city, pick the suggestion, read the page text |

## How it works

```
host.py  ──  Claude (Messages API, tool use)
   │
   ├── client.py ── stdio ── weather_USA.py     (httpx -> NWS JSON API)
   └── client.py ── stdio ── weather_Israel.py  (Playwright -> browser)
```

- **`client.py`**: one `MCPClient` per server. It starts the server as a subprocess over stdio, opens an MCP `ClientSession` and lists its tools.
- **`host.py`**: collects the tools from every client and prefixes each name with its server (`weather_USA__get_forecast_in_USA`), so tools from different servers cannot collide. It routes each `tool_use` block back to the server that owns the tool and loops until Claude answers without calling a tool, for at most `MAX_AGENT_STEPS` model calls per question. If a tool fails (unknown tool, server not connected, or the call raises), the host does not crash: it sends the error back to Claude as a `tool_result` with `is_error: true`, so Claude can retry differently or tell the user what went wrong.
- **`weather_Israel.py`**: keeps one shared browser page between tool calls. The page-reading tool strips scripts and navigation, removes duplicate lines and caps the text at 8,000 characters before it reaches the model.

## Setup

Requires Python 3.13+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run playwright install chrome
cp .env.example .env   # then put your Anthropic API key in .env
```

## Run

```bash
uv run host.py
```

Example questions:

- `Are there any weather alerts in CA?`
- `What's the forecast for latitude 40.71, longitude -74.01?`
- `What's the weather in Jerusalem tomorrow?`

Type `quit` to exit.

## Configuration

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key (required) |
| `SSL_VERIFY` | Leave at `true`. Set to `false` only on a network whose proxy intercepts TLS. |
| `MAX_AGENT_STEPS` | Most model calls per question before the host stops and says so (default `10`). |
