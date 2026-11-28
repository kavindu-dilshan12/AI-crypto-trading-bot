# Architecture
```mermaid
flowchart TD
 A[Binance public market data] --> B[BTC ETH SOL PAPER runner]
 A --> C[Independent Telegram assistant]
 B --> D[Existing analysis and risk gates]
 D --> E[Isolated PAPER state and journal]
 C --> F[Existing analysis pipeline]
 F --> G[SQLite personal watchlist]
 G --> H[Private Telegram reports]
```
Separate processes, no shared financial writes. Shared IP quota is not yet coordinated.
