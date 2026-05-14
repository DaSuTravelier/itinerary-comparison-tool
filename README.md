# Itinerary Comparison Tool

Automated QA tool that compares itinerary data between **TC** (Travelier Connect) and **12go** (OneTwoGo) sources from the Travelier search API. It fetches search results, identifies matching pairs across both sources, computes field-level diffs, and generates an interactive HTML report with side-by-side comparison.

Supports multiple integrations — currently **Flixbus** and **Deonibus**.

## How It Works

The tool runs through the following pipeline:

1. **Search** — Calls the itinerary search API with the configured route, date, and passenger count.
2. **Source Detection** — Classifies every returned itinerary as TC or 12go by decoding the itinerary ID (TLV-encoded cipher) and reading the embedded integration name.
3. **Matching** — Pairs up TC and 12go items (vehicles, segments, itineraries) that represent the same route/departure using integration-specific matching logic.
4. **Detail Fetch** — For each matched itinerary pair, fetches the full itinerary detail from the individual GET endpoint.
5. **Diff Computation** — Performs deep recursive comparison of the paired JSON objects and records every field-level difference.
6. **Report Generation** — Produces a self-contained HTML report and starts a local server to serve it.

### Report Structure

The report has two top-level tabs:

- **Search Results** — Compares the raw search API data. Sub-tabs for Vehicles, Segments, and Itineraries. Shows TC/12go source counts, matched pairs with diffs, and unmatched item IDs grouped by source.
- **Get Itinerary** — Compares the detailed itinerary responses (from individual GET calls). Includes a **Reserve** button for each pair that triggers side-by-side booking comparison through the bookings API.

Each comparison pair shows:
- A diff table listing every differing field path with TC and 12go values
- Collapsible full JSON view with inline diff highlighting
- Foldable JSON nodes (click ▼ to collapse/expand objects and arrays)

## Requirements

- **Python 3.7+** (uses only the standard library — no pip dependencies)
- **macOS / Linux / Windows** (the `.command` launcher is macOS-specific, but `compare.py` works anywhere)

## Setup

1. Clone the repository:
   ```bash
   git clone https://github.com/DaSuTravelier/itinerary-comparison-tool.git
   cd itinerary-comparison-tool
   ```

2. Copy the example config and edit it:
   ```bash
   cp config.example.json config.json
   ```

3. Edit `config.json` — set your `api_key` and search parameters (see Configuration below).

   > **Note:** `config.json` is gitignored. Your API key stays local and is never committed.

## Configuration

All settings are in `config.json`. Here is a full example:

```json
{
    "api_key": "YOUR_TRAVELIER_API_KEY_HERE",
    "integration": "flixbus",
    "search": {
        "pax": "1",
        "departures": "AUCANCB4",
        "arrivals": "AUSYDSDN",
        "departure_date": "2026-03-15",
        "locale": "en"
    },
    "max_pairs": 3,
    "booking_data": {
        "email": "test@example.com",
        "mobile_phone": "+1234567890",
        "passengers": [
            {
                "first_name": "John",
                "last_name": "Doe",
                "dob": "1990-01-15"
            }
        ],
        "additional_fields": {
            "points_pickup": "Pickup Point 1",
            "points_dropoff": "Dropoff Point 1"
        }
    }
}
```

### Fields

| Field | Required | Description |
|-------|----------|-------------|
| `api_key` | Yes | Travelier API key (`x-api-key` header). Kept local — `config.json` is gitignored. |
| `integration` | No | `"flixbus"` (default) or `"deonibus"`. Determines source detection and matching strategy. |
| `search.pax` | Yes | Number of passengers (as string). |
| `search.departures` | Yes | Departure station code (e.g. `"AUCANCB4"`). |
| `search.arrivals` | Yes | Arrival station code (e.g. `"AUSYDSDN"`). |
| `search.departure_date` | Yes | Date in `YYYY-MM-DD` format. |
| `search.locale` | Yes | Locale string, e.g. `"en"`. |
| `max_pairs` | No | Maximum number of itinerary pairs to process. `0` = unlimited (default). Useful for faster runs during development. |
| `booking_data` | No | Passenger and contact details used by the Reserve button to test booking creation through both sources. |

### Integration Differences

| | Flixbus | Deonibus |
|---|---------|----------|
| **Source detection** | TLV decode → integration = `"flixbus"` vs `"onetwogo"` | TLV decode → integration = `"deonibus"` vs `"onetwogo"` |
| **Segment matching** | ID-based (`FLIXBUSF`/`FLIXBUSX` prefix normalization) | Route-based (from_station + to_station + departure_time + arrival_time) |
| **Vehicle matching** | ID-based (prefix normalization) | Carrier pair mapping derived from shared routes |
| **Itinerary matching** | Departure segment list (normalized) | Route key extracted from departure segment ID strings |
| **Report labels** | TC (FLIXBUSF) / 12go (FLIXBUSX) | TC (Deonibus) / 12go |

## Usage

### Option 1: Command line

```bash
python3 compare.py
```

### Option 2: macOS double-click

Double-click `Run Comparison.command` in Finder. It opens a terminal, runs the comparison, and waits for you to close.

### What happens

1. The tool prints progress to the terminal:
   ```
   ╔══════════════════════════════════════════════════════════╗
   ║  Flixbus Itinerary Comparison Tool                      ║
   ╚══════════════════════════════════════════════════════════╝

     Integration: flixbus
     Search: {'pax': '1', 'departures': 'AUCANCB4', ...}
     Max pairs: 3

   Step 1: Fetching search results...
     ✓ Data received
     Total: 8 vehicles, 62 segments, 31 itineraries
   ...
   ```

2. Once complete, it opens the HTML report in your default browser at `http://127.0.0.1:8787`.

3. The local server stays running so the **Reserve** buttons work (they make booking API calls through the server). Press `Ctrl+C` in the terminal to stop.

### Output Files

| File | Description |
|------|-------------|
| `comparison_report.html` | Self-contained HTML report (gitignored). |
| `api_responses.log` | Raw JSON log of every API request/response (gitignored). Useful for debugging. |

## Project Structure

```
├── compare.py              # Main script — API calls, matching, diffing, report generation, local server
├── config.json             # Your active configuration — contains api_key (gitignored, keep local)
├── config.example.json     # Example configuration for reference
├── Run Comparison.command  # macOS double-click launcher
├── .gitignore
└── README.md
```
