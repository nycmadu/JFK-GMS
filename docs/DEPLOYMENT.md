# Deployment

Tested with Docker Compose. Needs 2 vCPU and 4 GB of memory for a live board (2 GB is enough for demo mode), and
20 GB of disk.

## Ubuntu 22.04 or 24.04

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker
git clone https://github.com/nycmadu/JFK-GMS.git && cd JFK-GMS
cp .env.example .env && chmod 600 .env
sed -i "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(openssl rand -hex 24)/; s/^INGEST_API_KEY=.*/INGEST_API_KEY=$(openssl rand -hex 32)/" .env
nano .env                       # APP_MODE=live and your SWIM credentials
docker compose up -d --build
docker compose ps               # db and backend should be healthy
```

Migrations run at start. Containers restart after a reboot. Changing `POSTGRES_PASSWORD` later does not change the
password inside an existing database.

## AWS EC2

- **Instance:** Ubuntu 24.04, `t3.medium` or `t4g.medium`, 20 GB gp3.
- **Inbound:** SSH from your address only. Do **not** open 8080. Use the tunnel below, or
  `ssh -L 8080:localhost:8080 ubuntu@HOST`.
- **Outbound:** HTTPS, and TCP **55443** to `*.swim.faa.gov`. The default security group allows both.

## Cloudflare Tunnel

1. Cloudflare Zero Trust → Networks → Tunnels → create a tunnel, choose Docker, and copy the token.
2. Add a public hostname with service `http://web:80`.
3. Put the token in `.env` as `TUNNEL_TOKEN`, then `docker compose --profile tunnel up -d`.
4. **Zero Trust → Access → Applications: add a policy for that hostname.** The app has no login of its own, so without
   this anyone with the address can read it. Scripts that push data need an Access service token too.

WebSockets work through the tunnel with no extra settings.

## Running it

| Task | Command |
|---|---|
| Logs | `docker compose logs -f backend` |
| Update | `git pull && docker compose up -d --build` |
| Back up | `docker compose exec -T db pg_dump -U gms gms \| gzip > gms.sql.gz` |
| Apply `.env` changes | `docker compose up -d` |

## If something looks wrong

| Symptom | Likely cause |
|---|---|
| Feed shows *error* | The log line names the reason. Check host, VPN and queue against the portal; the host differs between subscriptions |
| TLS or certificate error | Check the server clock. `SWIM_TLS_VALIDATE=false` turns checking off, at your own risk |
| Connected, but few messages | Another consumer is on the same queue |
| Connected, but no gates confirmed | Expected on SWIM alone for arrivals. Add a supplemental source |
| Browser keeps reconnecting | A proxy is changing the `Host` header. Pass it through, or add the site to `ALLOWED_ORIGINS` |

Run one backend. The live picture is held in its memory, so a second copy would split the queue.
