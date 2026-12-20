# Connectra - Vehicle Contact Directory 🚗📞

A Python & FastAPI application. It allows vehicle owners to register their vehicle plate numbers along with their contact phone numbers. Anyone can search any vehicle plate without logging in to reach the owner directly (useful for blocked parking, emergencies, flat tires, or open windows).

---

## 🛠 Tech Stack

- **Backend**: [FastAPI](https://fastapi.tiangolo.com/) (Python 3.13)
- **Database**: SQLite (built-in, with SQLAlchemy ORM) &rarr; ready to switch to PostgreSQL
- **Frontend**: Server-rendered Jinja2 templates, locally built Tailwind CSS, and Lucide icons
- **Authentication**: JWT Cookie session auth + `bcrypt` password hashing
- **Server**: Uvicorn ASGI server

---

## ✨ Features Built in This MVP

1. **Public Vehicle Search (No Login Required)**:
   - Visitors land on `/` and can immediately enter any vehicle registration number (e.g. `DL 01 AB 1234` or `MH 12 XY 9999`).
   - Normalizes input (ignores spaces, hyphens, lowercase) so matches are accurate.
   - If found:
     - Displays a masked contact number and the public vehicle note.
     - Offers a one-time guest alert with an optional callback number and photo; chatting requires sign-in.
     - Displays optional owner notes (e.g., parking instructions).
   - If not found:
     - Displays a helpful alert with a direct prompt for the owner to register.

2. **Separate Owner Portal (Add / Manage Vehicles)**:
   - **Sign Up / Sign In**: Verified email registration; sign in with a mobile number or email and password.
   - **Owner Dashboard**:
     - Submit new vehicles with an RC document for founder approval, contact numbers, and public notes.
     - View all registered vehicles.
     - Manage vehicle visibility, QR stickers, and shared access.
     - Remove / manage registered vehicles.

3. **REST API Endpoint**:
   - `GET /api/search?q=DL01AB1234` returns JSON for future mobile apps or integrations.

---

## 🚀 How to Run

1. **Install Dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

2. **Start the Web Application**:
   Configure `.env` first, using `.env.example` as a reference. Keep an existing `.env` intact. Set a private random `SECRET_KEY` of at least 32 characters; generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Use the same stable secret on all deployed workers. Configure the database, public URL, and Brevo sender for account emails.

   ```bash
   python run.py
   ```

3. **Open in Browser**:
   - Web App: [http://127.0.0.1:8000](http://127.0.0.1:8000)
   - Interactive API Docs: [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)


### Rebuild frontend assets

Connectra serves the generated stylesheet and icon bundle from `app/static`. After changing Tailwind classes or icons in a template, run `npm ci` and `npm run build` from `frontend/`, then commit the updated assets. For new icons chosen dynamically by Jinja, add their names to `frontend/copy-icons.cjs` before rebuilding.

### Vehicle alert emails

Sending a vehicle alert also attempts an email through Brevo when the owner has an email address on file. The recipient address stays on the server. The alert remains available in Connectra if an external notification provider fails.

1. Verify a sender email in Brevo under **Settings → Senders, Domains, IPs → Senders**.
2. Create a Brevo API key and set `BREVO_API_KEY` and `BREVO_FROM_EMAIL` in your local `.env` and Vercel environment settings.
3. Restart or redeploy Connectra to apply the settings.

### Deploy on Vercel

Import the repository as a FastAPI project. Vercel serves the application from `app/main.py`.

The deployment uses PostgreSQL through `psycopg2`; use a `postgres://`, `postgresql://`, or `postgresql+psycopg2://` connection URL. SQLite and `run.py` remain available for local development. The deployment ignore files exclude local secrets, caches, test data, and developer tooling from uploads or the function bundle. UI UX Pro Max stays in the repository for design work. Build frontend changes locally before deploying the committed assets in `app/static`.

Set these environment variables in the Vercel project before deploying:

| Variable | Value |
| --- | --- |
| `DATABASE_URL` | The PostgreSQL connection URL used by the existing deployment if you want to retain its accounts and vehicles |
| `SECRET_KEY` | A strong secret for signing Connectra sessions |
| `CONNECTRA_FOUNDER_EMAIL` | The verified account email permitted to review vehicle documents |
| `APP_BASE_URL` | The public HTTPS origin for account email links |
| `BREVO_API_KEY` | The credential used to send account and vehicle owner emails |
| `BREVO_FROM_EMAIL` | The active sender address configured in Brevo |
| `FIREBASE_API_KEY` | Optional compatibility for previously issued Firebase signup links |

### Branded email verification

New signup verification, password recovery, and email change messages use the responsive HTML template in `app/templates/emails/account_link.html` and the verified Brevo sender. Each link expires after 30 minutes and is stored only as a hash. Opening a signup verification link verifies the email, creates the account and optional vehicle, and signs the user in on that browser. The success page links directly to the dashboard. Signup links are single-use; automated mail link scanners can consume them. Password reset and email-change links still require a form submission.

Set `APP_BASE_URL` to the deployed site's HTTPS origin (for example `https://connectra-seven.vercel.app`). Localhost links work automatically during local development. The app never uses an arbitrary request host to generate production links. Previously issued Firebase verification links continue to work at `/auth/email-action` when `FIREBASE_API_KEY` is configured.

### Installable app and push notifications

Connectra includes a web app manifest, home-screen icons, a service worker, and an offline connection screen. Use **Install Connectra** when your browser offers it, or the browser's Install app menu. On iPhone/iPad, add the site to the Home Screen from Safari and open the installed app before enabling notifications (supported on iOS/iPadOS 16.4+).

In **Account → Connectra on your device**, choose **Enable notifications**. Permission is requested only after this button is tapped. New chat messages and vehicle alerts trigger notifications for opted-in devices. Notifications show generic text, not private message contents or phone numbers. Disable notifications per device in the same section. The service worker caches only app icons and the public offline screen; account pages, conversations, and API responses are never cached. Delivery depends on browser/OS support, permissions, connectivity, and push-service availability.

Local push keys are generated with `python scripts/configure_push.py`; an existing key pair is preserved. To activate push on Vercel's **connectra** project, copy `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`, and `VAPID_SUBJECT` from local `.env` into the Production environment and redeploy. Keep the private key secret and preserve the key pair across releases. `VAPID_SUBJECT` is a `mailto:` contact for the push services. Push uses standard Web Push directly and does not require Firebase or Brevo credits.

The `push_subscriptions` table is created by the existing startup initialization. Push delivery runs after the triggering message/alert response through FastAPI background tasks; failures do not roll back messages. Expired subscriptions are pruned, password/email changes invalidate old notification bindings, and logging out removes subscriptions associated with that login session. `pywebpush` is included in `requirements.txt`.

### Scan a plate from a photo

Select **Scan number plate** on search to take a photo on a supported mobile device or upload a photo. Connectra uses PaddleOCR.js with the PP-OCRv6 tiny models in the browser. Model files are served from `app/static/ocr`; photos are processed locally and are not uploaded to Connectra. Review or edit the detected Indian plate, then select **Use this number** to search. Clear, close-up photos work best; blur, glare, unusual fonts, and angled plates can cause errors. Manual entry remains available. Model source and license details are in `app/static/ocr/README.md`.

### Account controls

- Select **Forgot password?** on the sign-in page, or visit `/forgot-password`.
- Select **Forgot email?**, or visit `/forgot-email`, to send a password recovery link to the account's saved email using a registered mobile number or vehicle plate. The page never reveals the saved address or confirms whether an account exists. This requires access to the saved inbox and shares the password-reset email cooldown.
- Select **Account** in the navigation to update your name or mobile number, confirm a new email address, change your password, sign out everywhere, download account data, or delete your account.
- Changing a phone number does not change existing vehicle contact numbers; manage those under **My vehicles**.
- Password and verified email changes invalidate older sessions. Sessions created before this update must sign in once again.
- Signup verification, successful password recovery, and confirmed email changes issue a fresh session and link directly to the dashboard. Account settings reuse authentication for 15 minutes after signing in or confirming a password. Name-only edits need no password; older sessions must confirm a password for sensitive edits. Account deletion and signing out everywhere still require explicit password confirmation.
- New tables (`account_links`, `account_rate_limits`, and `registration_links`) are created by the existing startup database initialization. No existing columns or records are removed.
- Account deletion removes local Connectra records and related conversations. Previously created Firebase verification identities and provider delivery logs follow those providers' separate retention settings.
- Run account integration checks with `python -m unittest discover -s tests -v`. Tests use an isolated in-memory database and mocked email delivery.

After deployment, verify `/health`, sign-in, registration, recovery, and owner email. If Brevo restricts API access by IP, configure it for the deployment's outgoing network.

### Private internet audio calls

Signed-in visitors can request an audio call from a vehicle search result or its conversation. The owner receives an in-app request and chooses Accept or Decline. Microphone access is requested only on Request/Accept; phone numbers are not sent through the signaling API. Both parties must keep Connectra open. Mute and End call are available during a call. Navigating away ends that browser's call. Incoming requests expire after 45 seconds, active calls are limited to 20 minutes, and disconnected peers time out. Audio is transported by WebRTC, not recorded or stored by Connectra. Temporary session descriptions are cleared when a call ends and expired rows are pruned.

Vercel instances share signaling through the new `internet_calls` database table, created at startup. HTTPS is required outside localhost. A public STUN server is provided for initial testing; configure `TURN_URLS` (comma-separated `turn:`/`turns:` URLs), `TURN_USERNAME`, and `TURN_CREDENTIAL` from a TURN provider or coturn deployment for reliable connections across networks. These credentials are delivered to signed-in browser clients for relay access; use restricted provider credentials and rotate them according to your provider's guidance. This feature does not use Twilio telephone calling or Brevo email. In-app requests are not background phone calls or emergency calling.

### Parking return estimate

In My vehicles, choose **5 min**, **10 min**, or **15 min** under **I’ll be back in…**, or select **Custom time** to enter a whole number from **1 to 1,500 minutes** and select **Set time**. The estimate appears on public search and QR lookup results with a live countdown. Setting another duration replaces the current countdown; owners can clear it early. Expired estimates are ignored by the server and removed by the browser countdown; no scheduled job or extra email is needed. Open pages check for changed estimates every 30 seconds while visible. Alerts and chat remain available. Hiding a vehicle clears its estimate.

Only an approved, visible vehicle's owner can start an estimate. The `vehicle_parking_status` table is created at startup without altering existing vehicle columns. Local device clock settings do not determine the countdown: the browser uses the server's remaining duration. Run `node tests/parking_status.test.cjs` for timer checks.

### Alert progress

My Alerts, guest tracking links, and the search result track **Sent → Seen → Responded → Resolved**, with recorded times displayed in the viewer's local time zone. "Seen" means the vehicle owner or an accepted shared member viewed the alert details in a visible Connectra page or foreground alert popup. Background polling, email delivery, the sender viewing their own alert, and hidden browser tabs do not create seen receipts. Replying or resolving also records that the recipient saw the alert. Resolving without a reply leaves the response step marked "No reply sent."

The new `alert_progress` table is created at startup, without changing existing alert columns. Historical milestones without recorded timestamps show "Time unavailable." The first recorded time for each milestone is preserved, and progress records are deleted with the associated alert. Run the browser-logic checks with `node tests/alert_tracking.test.cjs` and the full integration suite with `python -m unittest discover -s tests`.

### Alert photo attachments

The alert form supports one optional JPG, PNG, or WebP photo. The browser accepts up to 12 MB and resizes it before sending; direct uploads are limited to 3 MB. The server validates the decoded image, limits its dimensions, removes metadata, and stores a JPEG of at most 500 KB in the `alert_photos` database table. Startup creates this table; no external storage credentials are required. Photos are loaded separately from alert lists.

The sender, vehicle owner, accepted vehicle members, and holders of that alert's valid private guest tracking link can open the photo. Photos are never served through public static URLs. Owner alert emails carry the compressed JPEG and reference its filename with a CID image inside the message, so rendering does not require a request to the deployment. Removing the alert, vehicle, or account removes the stored photo; copies already delivered in email remain in the recipient's mailbox.

### Vehicle approval and request protections

Adding a vehicle during signup or from My vehicles requires an RC document. Pending and rejected vehicles cannot appear in lookup results or generate stickers. The founder account opens **Founder** from the top navigation to approve or reject a request. Owners receive the decision in Connectra and on opted-in push devices; rejected requests can be resubmitted. RC and supporting documents are restricted to the owner and founder, and their stored contents are deleted after the decision.

Sign-in, alert, chat, and masked-call endpoints have database-backed request limits. Browser actions reject foreign origins, account forms retain their CSRF checks, and request bodies are capped at 6 MiB before parsing (individual file limits still apply). Dynamic responses are not cached. `/health` returns 503 when the database cannot be reached. Internal error details remain server-side by default; `CONNECTRA_DEBUG=1` enables escaped local error pages and is ignored on Vercel.
