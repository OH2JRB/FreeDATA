# freedata_gui

The browser front end of FreeDATA: a Vue 3 single-page app built with Vite. The FreeDATA server
serves the production build in `dist/` at `/gui`. Developer documentation is in
[docs/](docs/README.md).

Vite needs Node `^20.19` or `>=22.12`.

## Project setup

```
npm ci
```

## Scripts

| Command | What it does |
|---|---|
| `npm run serve` | Dev server with hot reload at `http://localhost:8080/gui/`; it talks to a FreeDATA server on port 5000 of the same host |
| `npm run build` | Production build into `dist/` |
| `npm run preview` | Serves the built `dist/` locally, without the FreeDATA server |
| `npm run lint` | Runs ESLint (does not fix files) |
| `npm run sbom` | Writes a CycloneDX bill of materials to `freedata-gui.cdx.json` |
