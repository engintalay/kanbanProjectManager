# Kanban Proje Yönetim Sistemi

Yerel ağda (LAN) çalışan, **Python + Django** tabanlı, Docker Compose ile (nginx + Gunicorn + PostgreSQL) deploy edilen web uygulaması. Jira Server / Data Center REST API'sine bağlanarak issue'ları okur. Jira'ya yazma **şu an salt okunur modda kapalıdır** (`JIRA_WRITE_ENABLED=False`). Kanban kartları uygulamanın kendi veritabanında takip edilir.

## Özellikler

- **5 seviye hiyerarşik rol** — Admin → Proje Yöneticisi → Proje Programcısı → Raportör → İzleyici.
- **Kendi auth sistemi** — admin-only kullanıcı kaydı, `RoleLevelMiddleware` her isteğe `request.role_level` aktarır; view'lar `_can_*` yardımcılarıyla yetki denetler.
- **Jira entegrasyonu (READ)** — issue bilgilerini okur, JQL ile içe aktarır, durum havuzunu senkronlar. Jira'ya yazma (durum geçişi) kodda mevcut ama `JIRA_WRITE_ENABLED=False` olduğu için çağrılmaz.
- **Kullanıcı bazlı Jira bağlantı izolasyonu** — her kullanıcı (admin dahil) yalnızca kendi bağlantılarını görür ve yönetir. Proje senkronizasyonu proje erişimine bağlıdır; Jira yetkisi Jira tarafında denetlenir, hata alınırsa güncelleme yapılmaz.
- **Varsayılan bağlantı uyarısı** — varsayılan Jira bağlantısı olmayan yöneticilere her sayfada global uyarı banner'ı gösterilir.
- **Şifreli Jira credential yönetimi** — `EncryptedCharField` (Fernet) ile veritabanında şifreli saklanır.
- **Uygulama içi sprint yönetimi** — Jira tarafında sprint oluşturulmaz/güncellenmez; tamamen uygulama içinde yapılır.
- **Docker Compose** — `nginx` + `web` (Gunicorn) + `db` (PostgreSQL) olmak üzere üç servis, kolay LAN deploy.

## Teknoloji Stack

| Katman | Seçim |
|--------|-------|
| Backend | Django 5.2 (Python 3.13) |
| Veritabanı | PostgreSQL (Docker/LAN) / SQLite (yerel) |
| Frontend | Django Templates + inline JS + Chart.js |
| Jira | `jira` resmi SDK + `requests` (READ; yazma `JIRA_WRITE_ENABLED=False` ile kapalı) |
| Deploy | Docker Compose (Gunicorn + Nginx + Postgres) |

## Proje Yapısı

```
.
├── kanban/                 # Django projesi (settings, urls, wsgi)
├── kanbanapp/              # Uygulama: modeller, views, templates, middleware
│   ├── models.py           # Role, User, Project, Jira*, Kanban*
│   ├── fields.py           # EncryptedCharField (Fernet)
│   ├── middleware.py       # role_level + @role_required (view'lar _can_* kullanır)
│   ├── context_processors.py
│   ├── management/commands/seed_initial.py  # rol + admin seed
│   └── templates/          # base, login, register, dashboard, projects
├── nginx/                  # reverse proxy config
├── requirements.txt
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── .gitignore
└── PLAN.md                 # tam proje planı
```

## Yerel Kurulum (SQLite)

1. Sanal ortam oluştur:

   ```bash
   python -m venv .venv && source .venv/bin/activate
   ```

2. Bağımlılıkları kur:

   ```bash
   pip install -r requirements.txt
   ```

3. SQLite ile çalıştır (varsayılan: `POSTGRES_HOST` ayarlanmadığında):

   ```bash
   python manage.py migrate
   python manage.py seed_initial   # DJANGO_ADMIN_USER / DJANGO_ADMIN_PASSWORD varsa admin oluşturur
   ```

4. Yönetici paneli:

   ```bash
   python manage.py runserver
   ```

   → `http://localhost:8000/`

   **Not:** Yerel geliştirme için static dosyaları (`/static/...`) çalışması `DEBUG=True` gerekir. `.env` içinde `DEBUG=True` yapın (veya çalıştırırken `DEBUG=True python manage.py runserver`). Production (gunicorn + nginx) için `DEBUG=False` kalır; o zaman `collectstatic` çalışıp nginx static'ı servis eder.

## Docker / LAN Kurulumu

1. `.env` dosyasını kopyala ve düzenle:

   ```bash
   cp .env.example .env
   ```

2. **Şifre şifreleme anahtarını** üret (bir kez, sonra asla kaydetme):

   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Çıktıyı `.env` içinde `ENCRYPTION_KEY=` satırına yapıştır.

3. İsteğe bağlı başlatıcı admin:

   ```bash
   DJANGO_ADMIN_USER=admin DJANGO_ADMIN_PASSWORD=admin12345 \
     docker compose up --build -d
   ```

   `.env` içinde `DJANGO_ADMIN_USER` / `DJANGO_ADMIN_PASSWORD` varsa, ilk çalışmada otomatik oluşturulur.

4. Uygulamaya bağlan (`.env` üzerinden):

   ```
   http://<lan-ip>:8008/
   ```

   Container yapısı: `nginx:8008` → `web:8000` (Gunicorn) → `db:5432` (PostgreSQL).

## Rol ve Yetkilendirme

| Seviye | Rol | Yetkiler |
|--------|-----|----------|
| 1 | Admin | Tüm yetkiler (rol/proje/Jira bağlantısı/rapor) |
| 2 | Proje Yöneticisi | Kendi projesi: kart, kolon, durum, Jira yenileme, rapor |
| 3 | Proje Programcısı | Kendi projesi: kart oluşturma/düzenleme, görüntüleme |
| 4 | Raportör | Rapor/dashboard görüntüleme (kart düzenleme yok) |
| 5 | İzleyici | Sadece görüntüleme |

Kullanıcı kaydı **sadece Admin** tarafından yapılabilir. Yetki seviyesi, `RoleLevelMiddleware` her isteğe `request.role_level` olarak aktarır. `@role_required(level)` dekoratörü `middleware.py` içinde tanımlıdır; mevcut view'lar bunun yerine `_can_manage_project`, `_can_manage_jira` gibi yardımcıları kullanır.

## Jira Entegrasyonu (READ)

- Uygulama projeleri Jira projelerinden bağımsızdır; Jira issue'ları uygulamaya dahil edilir.
- Credential'lar veritabanında şifreli saklanır. **Her kullanıcı yalnızca kendi bağlantılarını görür ve yönetir** (admin dahil); başka kullanıcının bağlantısı listelenmez.
- Çekim **yalnızca manuel** ("Yenile" butonu) yapılır; `RefreshLog` tutulur.
- **Sprint yönetimi yalnızca uygulama içindedir** — Jira tarafında sprint değiştirilmez.
- Proje yenileme / kart tazeleme **proje erişimine** bağlıdır: projeyi yönetebilen kullanıcı senkronizasyonu tetikleyebilir. Yetki Jira tarafında denetlenir; Jira hata dönerse uygulama güncelleme yapmaz ve hatayı gösterir.
- Jira'ya yazma (durum geçişi) `settings.JIRA_WRITE_ENABLED = False` olduğu için **kapalıdır**; açmak için ortam değişkeni `JIRA_WRITE_ENABLED=1`.

## Veritabanı Şeması (Faz 1)

`kanbanapp/models.py`:

- **Role** — id, name, slug, level (1-5), description
- **User** (`AbstractUser`) — role, project, email, parent_link
- **Project** — name, key, description, jira_connection, created_by
- **ProjectMember** — project, user, created_at
- **JiraConnection** — name, host, username, password (EncryptedCharField), is_default, created_by
- **JiraStatus** — jira_status_key, name, color, jira_id, is_hidden (sistem geneli gizleme)
- **KanbanColumn** — status_type (jira/custom), project, name, color, position
- **KanbanCard** — project, column, title, description, difficulty_level (Fibonacci 1-89), initial_difficulty_level, requested_difficulty_level, developer_assessment, parent_card (sub-task), is_sub_task, assignee, sprint, jira_issue_id, jira_key, is_extra, position
- **StatusMapping** — project, app_status, jira_status, position (Kanban kolonu ↔ Jira durumu eşlemesi)
- **Sprint** — project, name, start_date, duration, team_members, status, total_difficulty, default_capacity
- **IssueRequest** — project, card, type (difficulty_change/split/reassign), reason, requested_difficulty, description, status (pending/approved/rejected), requested_by, assigned_to
- **JiraIssue** — project, jira_id, jira_key, summary, description, status_id, status_key, assignee, reporter, created, updated, sprint, epic_key, blocks, blocked_by (READ snapshot)
- **RefreshLog** — project, jira_connection, status, pulled_count, error, timestamp

## Yönetici Paneli

Django admin hazır gelir (`/admin/`). `seed_initial` komutu, ilk çalışmada 5 rolü ve (ortam değişkenlerinden) başlatıcı admin superuser'ı oluşturur.

## Fazlar

Detaylı yol haritası için **[PLAN.md](PLAN.md)**'ye bakın.

- **Faz 1 — Temel** ✅ Django iskelet, Docker kurulumu, migration, auth (login/admin-only), 5 hiyerarşik rol + permission.
- **Faz 2 — Proje & Jira Entegrasyonu** ✅ Proje CRUD, Jira bağlantı yönetimi (kullanıcı bazlı izolasyon), Fernet şifreleme, Jira issue çekme & durum eşleme, READ (yazma salt okunur modda kapalı).
- **Faz 3 — Kanban Core & Sprint Yönetimi** ✅ Kolon ve kart CRUD, Fibonacci zorluk derecelendirmesi (1-89), kart durum taşıma, iş bölme (sub-task), sprint kapasite takibi (%75 altı ve aşım uyarıları), bağımlılık ve bloklu iş uyarıları, geliştirici değişiklik talepleri (issue_requests).
- **Faz 4 — Raporlama & Dashboard** ✅ Kişiselleştirilmiş rol bazlı dashboard (programcı için atanmış/alınabilir işler, yönetici için talep/sprint izleme), Chart.js durum dağılımı ve sprint zorluk grafikleri, CSV dışa aktarım, zorluk sapma analiz raporu.
- **Faz 5 — Polishing & Testler** 🟡 Kısmi: 165 birim testi geçiyor; doküman senkronu, sprint onay kapısı ve ölü model temizliği yapıldı. Kalan: inline JS, `project_groups` yok.

## Güvenlik Notu

- `.env`, Jira credential'ları, `.venv/`, `logs/`, `.rag/`, `.serena/` **git tarafından yoksayılır** (`.gitignore`).
- `ENCRYPTION_KEY` bir Fernet anahtarıdır; **asla git'e yüklenmemeli** ve production'da her ortamda aynı gizli değerde tutulmalıdır.
