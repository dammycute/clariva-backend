# Putting the backend on AWS (production)

Use **Amazon ECS Express Mode**. (AWS App Runner stopped taking new customers on 30 April 2026.)
Prices, regions and console screens change, so check them in AWS as you go.

## Before you start
- Two-step sign-in on the AWS root account, a separate admin user, and a **budget alert**.
- Pick a region. Cape Town (`af-south-1`) must be enabled in the account first. Check ECS Express Mode is offered there.
- Production gets its **own** database and its **own** secrets. Never point it at the test database.

## 1. Database
Create **RDS for PostgreSQL**: not publicly accessible, automated backups on, deletion protection on.
Allow port 5432 only from the service's security group.

## 2. Secrets
Put these in **AWS Secrets Manager** and give them to the service as environment variables.

Make a new `SECRET_KEY`, `FERNET_KEYS` and `LOOKUP_HASH_KEY` for production. Run this once for each:

```bash
python -c "import secrets; print(secrets.token_urlsafe(50))"
```

**Back up `FERNET_KEYS` somewhere safe.** It unlocks the encrypted fields. If it is lost, that data cannot be read.
If you ever copy data from another database, you must use that database's key.

## 3. Settings

| Name | Production value |
|---|---|
| `DEBUG` | `False` |
| `SECRET_KEY`, `FERNET_KEYS`, `LOOKUP_HASH_KEY` | the new secrets, each one different |
| `DATABASE_URL` | `postgres://USER:PASSWORD@HOST:5432/DBNAME` (the port is required; URL-encode symbols in the password) |
| `DB_SSLMODE` | `require` |
| `CACHE_BACKEND` | `db` |
| `ALLOWED_HOSTS` | `api.clarriva.com` |
| `CORS_ALLOWED_ORIGINS` | `https://clarriva.com,https://www.clarriva.com` |
| `PLATFORM_DOMAIN` | `clarriva.com` (school addresses under it are allowed automatically) |
| `NUM_PROXIES` | `2` for Cloudflare plus the load balancer. Check that rate limits see real visitor addresses. |
| `SECURE_SSL_REDIRECT` | `True` |
| `ENABLE_ADMIN` | `False` |
| `RESEND_API_KEY`, `DEMO_NOTIFY_EMAIL`, `DEMO_FROM_EMAIL`, `BILLING_FROM_EMAIL` | your email settings |
| `PAYSTACK_SECRET_KEY`, `PAYSTACK_PUBLIC_KEY`, `PAYSTACK_SIGNING_SECRET` | test keys first |
| `PAYSTACK_CALLBACK_URL` | `https://clarriva.com/dashboard/billing` |
| `BILLING_CRON_SECRET` | a long random value |
| `BILLING_ENFORCE` | `False` until the checks at the end are done |

## 4. Build and publish the container
Create an **ECR** repository, then follow its "View push commands" button. They amount to:

```bash
docker build --platform linux/amd64 -t clarriva-api .
```

## 5. The service
Create an **ECS Express Mode** service from that image: container port `8000`, health check path `/health/`.
`/health/` answers the load balancer even though it calls by IP address.

## 6. First release, and every release after
Run these as **one-off ECS tasks** using the same image and settings.

Every release, before the new version takes traffic:

```bash
python manage.py migrate
```

First time only. This loads the states that signup and billing need, and is safe to run again:

```bash
python manage.py seed_locations
```

First time only, your platform admin account. `createsuperuser` alone is not enough: the console also needs the role.

```bash
python manage.py createsuperuser
```

```bash
python manage.py shell -c "from apps.accounts.models import User; print(User.objects.filter(username='YOUR_USERNAME').update(role='super_admin'))"
```

## 7. Domain and HTTPS
- Request a certificate for `api.clarriva.com` in **AWS Certificate Manager**, in the same region.
- Attach it to the load balancer.
- In Cloudflare DNS, point `api` at the load balancer. Set SSL/TLS to **Full (strict)**.

## 8. Billing reminders
Once the worker in section 9 is running, the worker sends them (a daily job at 06:00 UTC), so no outside scheduler is needed.
Until then, `vercel.json` schedules do not run on AWS. Use **EventBridge Scheduler** to run a task once a day:

```bash
python manage.py billing_reminders
```

## 9. Background worker
Sign-up emails (and, later, all email, schedules and long jobs) run on a queue kept in the same Postgres. Run one
extra container from the same image and settings, next to the `api` one, and let it restart on its own:

```bash
python manage.py qcluster
```

Order matters: run `python manage.py migrate` first (it creates the queue tables), start the worker, and only then
set `TASK_BACKEND=queue` on the API. Without a worker, queued work just waits. Check it any time with:

```bash
python manage.py queue_check
```

What the worker does:

- **All email and text.** With `TASK_BACKEND=queue` a message is checked and logged during the request and sent by the
  worker. A provider that is down or slow is tried again up to 3 times; a refusal (bad address, unverified domain) is not.
  Texts are never tried twice, because the provider cannot tell a repeat from a new text.
- **Daily jobs** (listed in the database after every `migrate`, see `queue_check`; pause one from the Django admin under
  Scheduled tasks): the turn of the term for automatic schools (00:10 UTC), clearing old failed tasks (03:00), billing
  reminders (06:00), and the family message when a student has been absent three school days in a row (14:00).
- If both the worker and the Vercel cron in `vercel.json` run the billing reminders, one of them is redundant. Remove the
  cron from `vercel.json` once the worker runs for that environment.

Failed tasks keep their arguments, which can hold a sign-in code, so they are cleared after two days.

The test API (on Vercel) cannot run a worker. Run a second worker container with the **test** settings on the same
server and set `TASK_BACKEND=queue` on the test API too. Do not set `QUEUE_WORKERS` above 2 on a small server.

### Backup files on Cloudflare R2
The Backup button makes the file on the worker and keeps it in a private R2 bucket for 7 days (a daily job deletes older files). The admin gets a link that works for 15 minutes. One bucket per environment: `clarrivatest` for the test API, `clarrivaprod` for production, each with its own API token limited to that bucket (Object Read & Write).

Set `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and `R2_BUCKET` (AWS Secrets Manager for production, Vercel env for test). Never put the keys in the repository or in chat. The worker needs them too, so give them to the `worker` containers. Without all four the button still downloads straight from the request, as before. Backups need a worker (`TASK_BACKEND=queue`); on the thread default the file is made on a thread inside the web process.

## 10. Website
In the Cloudflare **build** settings set `NEXT_PUBLIC_API_URL=https://api.clarriva.com/api` and
`NEXT_PUBLIC_PLATFORM_DOMAIN=clarriva.com`, then rebuild. These values are fixed at build time.

## Checks before real schools and real money
1. `https://api.clarriva.com/health/` says healthy.
2. From `https://clarriva.com`: sign in works, and the demo form sends an email.
3. State term dates are entered in the admin console.
4. A Paystack **test** payment works, and a test webhook from the Paystack dashboard is accepted
   (webhook address: `https://api.clarriva.com/api/billing/webhook/`).
5. Every existing school has a covering period with a student count.
6. Restore a database backup once, to prove it works.

Only then use live Paystack keys and set `BILLING_ENFORCE=True`.
