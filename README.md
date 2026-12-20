# 📡 AI Finance Radar

Autonomiczny radar rynkowy działający 24/7 na **GitHub Actions** i hostowany na **Vercel**.
Co 15 minut sprawdza kurs **Bitcoina** i indeksu **S&P 500**, a gdy wykryje gwałtowny ruch ceny,
**Claude (Anthropic API + web search)** wyszukuje najnowsze wiadomości, ustala przyczynę i pisze
po polsku krótki artykuł, który trafia na stronę.

## Jak to działa

```
GitHub Actions (cron */15) ──► scripts/monitor.py
                                  ├─ CoinGecko  → BTC (cena, 1h, 24h)
                                  ├─ yfinance   → ^GSPC (cena, 1h, sesja)
                                  ├─ data/prices.json  (historia odczytów)
                                  └─ ruch > próg? ──► Claude Sonnet 4.6 + web_search
                                                       └─ data/news.json (artykuł PL)
                       git commit + push ◄────────────┘
Vercel / przeglądarka ◄── index.html + app.js czytają data/*.json (+ kurs BTC na żywo)
```

| Aktywo  | Źródło            | Próg alertu (vs poprzedni odczyt) |
|---------|-------------------|-----------------------------------|
| BTC     | CoinGecko (bez klucza) | > 1,5% |
| S&P 500 | yfinance `^GSPC`  | > 0,8% |

## Struktura

```
├── index.html, style.css, app.js   # strona (ciemny terminal finansowy, responsywna)
├── data/prices.json                # bieżące ceny + historia odczytów
├── data/news.json                  # alerty / artykuły (najnowsze na początku)
├── scripts/monitor.py              # skrypt monitorujący
├── requirements.txt
├── vercel.json                     # konfiguracja Vercel (pomija rebuild przy zmianie tylko danych)
└── .github/workflows/radar.yml     # automatyzacja co 15 min
```

## Konfiguracja (jednorazowo)

1. **Sekret API** – w repozytorium GitHub: *Settings → Secrets and variables → Actions → New repository secret*
   - Nazwa: `ANTHROPIC_API_KEY`, wartość: klucz z <https://console.anthropic.com>.
2. **Uprawnienia Actions** – *Settings → Actions → General → Workflow permissions* → zaznacz **Read and write permissions**
   (workflow commituje dane do repozytorium).
3. **Pierwszy test** – *Actions → AI Finance Radar → Run workflow*, w polu „force” wpisz `all`
   (lub `BTC` / `SPX`). Wymusza to wygenerowanie artykułu niezależnie od ruchu ceny.
4. **Vercel** – <https://vercel.com/new> → Import repozytorium `AI-Finance-Radar` → Framework preset: **Other** → Deploy.
   Brak kroku budowania – to czysta strona statyczna.

> Strona pobiera dane bezpośrednio z `raw.githubusercontent.com`, więc nowe alerty widać bez ponownego wdrożenia
> na Vercel (o ile repozytorium jest publiczne). Dla repozytorium prywatnego używa plików z wdrożenia –
> wtedy usuń `ignoreCommand` z `vercel.json`, aby Vercel przebudowywał stronę po każdym skanie.

## Uruchomienie lokalne

```bash
pip install -r requirements.txt
python scripts/monitor.py              # normalny skan
python scripts/monitor.py --force      # wymuś artykuły dla BTC i S&P 500
python scripts/monitor.py --force BTC  # tylko BTC
python -m http.server 8000             # podgląd strony: http://localhost:8000
```

Bez zmiennej `ANTHROPIC_API_KEY` skrypt nadal aktualizuje ceny, ale pomija generowanie artykułów.

## Uwagi

- Harmonogram GitHub Actions jest „best effort” – przy dużym obciążeniu uruchomienia mogą się opóźniać o kilka–kilkanaście minut.
- Koszt: artykuł powstaje tylko przy przekroczeniu progu, więc zapytań do API jest zwykle kilka dziennie.
- Treści generuje AI – mają charakter informacyjny i nie są poradą inwestycyjną.
