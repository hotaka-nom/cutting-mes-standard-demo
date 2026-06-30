# LAN HTTPS setup for iPhone QR scanning

## Architecture

```text
iPhone or PC -> https://192.168.1.100:443 -> Caddy Docker container -> http://host.docker.internal:8000 -> MES FastAPI
```

The MES application and its SQLite database remain on Windows. Do not start the old `docker-compose.https.yml`; it was an earlier full-container prototype and is not used by this configuration.

## 1. Start the existing MES

Start MES normally. Confirm both URLs work before starting Caddy:

- `http://127.0.0.1:8000/health`
- `http://192.168.1.100:8000/health`

Uvicorn must listen on all interfaces:

```powershell
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 2. Install mkcert and create a LAN certificate

Install mkcert on the Windows host, then run:

```powershell
mkcert -install
New-Item -ItemType Directory -Force .\certs
mkcert -cert-file .\certs\mes-192.168.1.100.pem -key-file .\certs\mes-192.168.1.100-key.pem 192.168.1.100
```

The two generated files are mounted read-only into Caddy. Their names must match `Caddyfile`.

## 3. Start the Caddy proxy

Open Docker Desktop, wait until it reports that the engine is running, then execute:

```powershell
.\start_https_proxy.ps1
```

Or run:

```powershell
docker compose -f docker-compose.yml up -d
docker compose -f docker-compose.yml ps
```

Check the proxy log with:

```powershell
docker logs mes-https-proxy
```

## 4. Windows Firewall

Run PowerShell as Administrator once:

```powershell
New-NetFirewallRule -DisplayName "MES HTTPS (TCP 443)" -Direction Inbound -Protocol TCP -LocalPort 443 -Action Allow
```

Verify from the server:

```powershell
netstat -ano | findstr :443
```

## 5. Trust the certificate on iPhone

1. Run `mkcert -CAROOT` on the Windows host.
2. Copy `rootCA.pem` from that directory to the iPhone using a managed internal transfer method.
3. Open it on the iPhone and install the configuration profile.
4. Open iOS Settings > General > About > Certificate Trust Settings.
5. Enable full trust for the mkcert root certificate.
6. Open `https://192.168.1.100/` in Safari. Do not include `:8000`.

Without this trust setting, Safari will reject the certificate and the camera API remains unavailable.

## Operation and verification

1. On PC, open `http://127.0.0.1:8000` and verify the existing MES works.
2. On PC, open `https://192.168.1.100` and log in.
3. On iPhone, open `https://192.168.1.100` and log in.
4. Open `/mobile/scan`. It is a secure context, so the QR camera button is enabled.
5. Permit camera use in Safari. The QR scanner requests `facingMode: environment` and uses html5-qrcode as the fallback scanner implementation.
6. Scan a product or machine QR code and continue to operation registration.

The HTTP URL remains available for normal MES use. On HTTP, only QR camera access is disabled; manual and selection-based registration remain available.

## Stop

```powershell
.\stop_https_proxy.ps1
```
