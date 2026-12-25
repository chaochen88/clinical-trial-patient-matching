# Single-server EC2 deployment

Use Ubuntu 24.04 x86-64 with Docker Engine and Compose v2. This setup is for
one synthetic Synthea collection and one coordinator account. All signed-in
users can see that collection. The admin account can see every screening and
use the review API. Sign in on the web page and use Sign out to revoke access.
Sessions expire after 30 inactive minutes. Automatic polling does not extend
a session. Active tabs share a session. Sessions live in the single API
process and end on restart. Screening jobs continue independently. Rotate passwords in
deployment/.env and recreate the API to revoke credentials.

## Launch and prepare

From WSL run `~/.local/bin/aws login --remote --profile matching --region us-east-2`.
Verify the intended account with `~/.local/bin/aws sts get-caller-identity --profile matching --region us-east-2`.
Run `bash deployment/launch.sh` once. This creates a billable m7i-flex.large in
the default VPC with an encrypted 60 GiB root disk, a local SSH key, an EC2
key pair and an SSH-only security group restricted to the current IP.
Record the instance ID and group ID. Look up its public IPv4 after startup.
Verify the SSH host key against EC2 console output before connecting with
`ssh -i ~/.ssh/clinical-screening ubuntu@PUBLIC_IP`.

On Ubuntu run these commands.

```sh
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2 git
sudo systemctl enable --now docker
sudo usermod -aG docker ubuntu
```

Reconnect for group membership to take effect. Docker access grants host
administration privileges. Use a trusted operator account.

```sh
git clone https://github.com/chaochen88/clinical-trial-patient-matching.git ~/matching
cd ~/matching/deployment
bash configure.sh
bash manage.sh prepare
docker compose build api
```

Keep the generated .env private and separately backed up. Do not regenerate
it for existing volumes. Set optional ANTHROPIC_API_KEY and ANTHROPIC_MODEL
only for approved synthetic inputs. Set LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY
and LANGFUSE_BASE_URL for optional tracing. After changing provider settings,
wait for active jobs to finish and run `docker compose up -d --no-build --no-deps api worker`.
Refresh the coordinator page to reload the available options. Tracing is
selected by default when configured. AI_LIMIT defaults to 100 assistant
requests and screening interpretation attempts combined per user per UTC day.
JOBS_LIMIT defaults to 30 submissions including cache hits. These quotas do
not enforce a dollar ceiling. Provider billing controls are separate.

## Load and verify

From the local repository transfer the prepared collection, trial snapshots
and database dump over SSH. Use a fresh destination.

```sh
scp -i ~/.ssh/clinical-screening data/AACT/0706_dump/postgres.dmp ubuntu@PUBLIC_IP:~/postgres.dmp
tar -C data -czf - patients trials | ssh -i ~/.ssh/clinical-screening ubuntu@PUBLIC_IP 'sudo tar --no-same-owner -C /srv/matching/data -xzf -'
```

On the host, from ~/matching/deployment, run the following.

```sh
sudo chown -R 10001:10001 /srv/matching/data
bash manage.sh import "$HOME/postgres.dmp"
docker compose up -d --no-build
bash manage.sh check
bash check.sh
```

The initial listener is loopback only. Use an SSH tunnel with
`-L 8080:localhost:8080` and visit http://localhost:8080. Use the generated
admin or coordinator password. Search a known AACT trial and run a one-patient
screening without live AI. The first retrieval downloads the pinned models. To use an existing cache,
copy the two matching revision directories with symlinks dereferenced into
/srv/matching/cache/hub under their original models--*/snapshots/ paths.
Give UID 10001 read access and set HF_HUB_OFFLINE=1 in deployment/.env before
recreating the worker.
Check a duplicate joins or reuses the job, a different trial queues, and
Run again bypasses completed results. Stop the worker mid-run and restart it.
The database lock releases on disconnection and the next worker resumes from
saved reports. Two interrupted attempts stop automatic recovery. Review
partial results before retrying. Verify CSV, assistant evidence and history
after a reboot. Keep patient profiles immutable and reimport into a new
collection when inputs change. Pause submissions during data updates.

## Enable public HTTPS

Run `bash public.sh PUBLIC_IP` on the server. For a domain use the DNS name
after its A record resolves to the instance. Permit inbound TCP 80 and 443
on the EC2 group for certificate validation and HTTPS. Keep database and
application ports private. IP mode requests a short-lived Let's Encrypt
certificate. Check `docker compose logs caddy` and verify HTTPS from an
external browser before sending credentials. Never bypass certificate errors.
Run `bash check.sh` once issuance succeeds. After a stop/start confirm the
new public IP and repeat public.sh or update DNS before using the app.
Stop EC2 between demonstrations after active work completes. Terminating the
instance deletes its root disk.

## Backup and recovery

Run `bash manage.sh backup /absolute/new-directory` during a maintenance
window. The API and worker stop briefly while the script saves both databases
and runtime data. Allow space for a full backup. Set S3_BACKUP_URI in the
calling environment to upload to an existing private bucket with AWS CLI
and an authorized role. Schedule via cron on the host if desired. Keep an
off-host copy and set retention on the bucket. Model caches regenerate.

For a restore drill use an empty DATA_ROOT, a separate Compose project and
a trusted backup. Run `bash manage.sh restore /absolute/backup-directory`
before prepare or migrate, then start Compose and repeat verification.
Monitor free space, queue age, heartbeats and daily counts with
`bash manage.sh check`. View logs with `docker compose logs --tail 100`.
The Docker local driver rotates service logs. Archive old run directories
only after verifying backups.

## Releases

GitHub Actions tests pushes and pull requests. Manual dispatch on main also
deploys to a configured production environment. Configure DEPLOY_HOST,
SSH_PRIVATE_KEY and SSH_KNOWN_HOSTS there and restrict deployments to trusted
maintainers. The runner must have a private or otherwise authorized SSH route.
The default SSH rule allows the original operator only. Keep it restricted.
For manual upgrades, back up, pull the desired revision, build api and run
`docker compose up -d --no-build`. Roll back by rebuilding the previous
revision and restoring a compatible backup to fresh storage if needed.
