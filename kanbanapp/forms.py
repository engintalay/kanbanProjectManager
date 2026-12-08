from django import forms

from .models import (
    CardComment,
    FIBONACCI_DIFFICULTIES,
    IssueRequest,
    JiraConnection,
    JiraIssue,
    JiraStatus,
    KanbanCard,
    KanbanColumn,
    Project,
    ProjectTicket,
    Sprint,
    StatusMapping,
    Theme,
    TicketAttachment,
    TicketComment,
    User,
)


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ["name", "key", "description", "jira_connection", "sync_jira_status", "default_jql", "jql_max_results"]
        labels = {
            "name": "Proje Adı",
            "key": "Proje Anahtarı (Key)",
            "description": "Açıklama",
            "jira_connection": "Jira Bağlantısı",
            "sync_jira_status": "Jira Statüsünü Aktar (Statü Senkronizasyonu)",
            "default_jql": "Varsayılan JQL Sorgusu",
            "jql_max_results": "Maksimum JQL Kayıt Sayısı (Limit)",
        }
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
            "key": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3}),
            "jira_connection": forms.Select(attrs={"class": "form-control"}),
            "sync_jira_status": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "default_jql": forms.TextInput(attrs={"class": "form-control", "placeholder": "Örn: project = \"KEY\" AND statusCategory != Done"}),
            "jql_max_results": forms.NumberInput(attrs={"class": "form-control", "min": "1", "max": "500", "placeholder": "100"}),
        }

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user", None)
        super().__init__(*args, **kwargs)
        # Scope Jira connections to the current user (full isolation).
        if self.user is not None:
            from .views import _user_jira_connections
            conn_qs = _user_jira_connections(self.user)
        else:
            conn_qs = JiraConnection.objects.none()
        # Mevcut projenin bağlantısı kullanıcıya ait olmasa bile formda korunsun
        # (proje erişimi olan kullanıcı bağlantıyı değiştirebilir/kaldırabilir).
        if self.instance and self.instance.pk and self.instance.jira_connection_id:
            conn_qs = (conn_qs | JiraConnection.objects.filter(pk=self.instance.jira_connection_id)).distinct()
        self.fields["jira_connection"].queryset = conn_qs
        self.fields["jira_connection"].required = False
        self.fields["jira_connection"].empty_label = "--- Jira Bağlantısı Seçin ---"
        self.fields["jira_connection"].help_text = "Projeye ait Jira sunucu bağlantısını seçin. Kartlar bu Jira üzerinden çekilecektir."
        self.fields["sync_jira_status"].help_text = "İşaret kaldırıldığında ('Jira statüsünü aktarma'), pano üzerindeki kart hareketleri Jira'ya aktarılmaz ve Jira yenilemelerinde kartların kolonları değiştirilmez."
        self.fields["default_jql"].required = False
        self.fields["default_jql"].help_text = "Yeni kart ekleme/arama ekranında otomatik çalıştırılacak varsayılan JQL sorgusu (boş bırakılırsa project = \"KEY\" kullanılır)."
        self.fields["jql_max_results"].required = False
        self.fields["jql_max_results"].initial = 100
        self.fields["jql_max_results"].help_text = "JQL aramasında getirilecek maksimum kayıt sayısı (varsayılan: 100, max: 500)."
        # If new project and default connection exists, pre-select it (user-scoped)
        if not self.instance.pk and not self.initial.get("jira_connection"):
            if self.user is not None:
                default_conn = conn_qs.filter(is_default=True).first() or conn_qs.first()
            else:
                default_conn = None
            if default_conn:
                self.initial["jira_connection"] = default_conn.id

    def clean_jira_connection(self):
        conn = self.cleaned_data.get("jira_connection")
        if conn is None:
            return conn
        if self.user is not None and conn is not None:
            # Kullanıcı kendi bağlantısını seçebilir; mevcut projenin bağlantısı
            # (başkasına ait olsa bile) korunabilir — Jira yetkisi Jira tarafında denetlenir.
            from .views import _owns_jira_connection
            is_current = bool(self.instance and self.instance.pk and self.instance.jira_connection_id == conn.id)
            if not (is_current or _owns_jira_connection(self.user, conn)):
                raise forms.ValidationError("Seçilen Jira bağlantısı size ait değil.")
        return conn

    def clean_jql_max_results(self):
        val = self.cleaned_data.get("jql_max_results")
        if not val:
            return 100
        try:
            return max(1, min(int(val), 500))
        except (ValueError, TypeError):
            return 100

    def clean_key(self):
        key = self.cleaned_data.get("key", "").strip()
        qs = Project.objects.filter(key=key)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("Bu proje anahtarı zaten kullanılıyor.")
        return key


class JiraConnectionForm(forms.ModelForm):
    class Meta:
        model = JiraConnection
        fields = ["name", "host", "username", "password", "disable_proxy", "is_default"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
            "host": forms.TextInput(attrs={"class": "form-control", "placeholder": "https://jira.example.com"}),
            "username": forms.TextInput(attrs={"class": "form-control"}),
            "password": forms.PasswordInput(attrs={"class": "form-control"}, render_value=False),
            "disable_proxy": forms.CheckboxInput(),
            "is_default": forms.CheckboxInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            self.fields["password"].required = False
            self.fields["password"].help_text = "Mevcut şifreyi/token'ı korumak için boş bırakın."

    def clean_password(self):
        pw = self.cleaned_data.get("password")
        if not pw and self.instance and self.instance.pk:
            return self.instance.password
        return pw

    def clean_host(self):
        host = self.cleaned_data.get("host", "").rstrip("/")
        if not host.startswith("http://") and not host.startswith("https://"):
            raise forms.ValidationError("Host bir URL olmalı (https://... ile başlatın).")
        return host


class KanbanColumnForm(forms.ModelForm):
    class Meta:
        model = KanbanColumn
        fields = ["name", "status_type", "color", "position"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "autofocus": True}),
            "status_type": forms.Select(attrs={"class": "form-control"}),
            "color": forms.HiddenInput(),
            "position": forms.NumberInput(attrs={"class": "form-control"}),
        }

ADMIN_PM_DIFFICULTIES = [
    ("", "--- Zorluk Seçin ---"),
    (1, "1 - Çok Kolay"),
    (2, "2 - Kolay"),
    (3, "3 - Orta (3)"),
    (5, "5 - Orta (5)"),
    (8, "8 - Zor"),
    (13, "13 - Çok Zor"),
    (21, "21 - Aşırı Zor"),
    (34, "34 - Kritik (Uyarı: Bölünmeli)"),
]


class KanbanCardForm(forms.ModelForm):
    """Kanban card with Fibonacci difficulty, assignee, and sprint linking."""

    class Meta:
        model = KanbanCard
        fields = [
            "column",
            "title",
            "description",
            "difficulty_level",
            "assignee",
            "sprint",
            "jira_key",
            "developer_assessment",
            "is_extra",
        ]
        widgets = {
            "column": forms.Select(attrs={"class": "form-control"}),
            "title": forms.TextInput(attrs={"class": "form-control", "readonly": "readonly"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3, "readonly": "readonly"}),
            "difficulty_level": forms.Select(choices=ADMIN_PM_DIFFICULTIES, attrs={"class": "form-control"}),
            "assignee": forms.Select(attrs={"class": "form-control"}),
            "sprint": forms.Select(attrs={"class": "form-control"}),
            "jira_key": forms.TextInput(attrs={"class": "form-control", "placeholder": "örn. KONF-42"}),
            "developer_assessment": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "is_extra": forms.HiddenInput(),
        }

    def __init__(self, *args, project=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        proj = project or getattr(self.instance, "project", None)
        if proj:
            self.fields["column"].queryset = proj.columns.all().order_by("position", "name")
            self.fields["sprint"].queryset = proj.sprints.all().order_by("position", "-created_at")
            from django.db.models import Q
            self.fields["assignee"].queryset = User.objects.filter(
                Q(project=proj) | Q(project_memberships__project=proj) | Q(created_projects=proj) | Q(is_superuser=True)
            ).distinct().order_by("username")

        # Title and description are sourced and updated from Jira
        self.fields["title"].required = False
        self.fields["description"].required = False
        self.fields["title"].widget.attrs["readonly"] = "readonly"
        self.fields["description"].widget.attrs["readonly"] = "readonly"
        if self.instance.pk:
            self.fields["title"].disabled = True
            self.fields["description"].disabled = True
        self.fields["title"].help_text = "Başlık Jira'dan çekilmektedir (değiştirilemez)."
        self.fields["description"].help_text = "Açıklama Jira'dan çekilmektedir (değiştirilemez)."

        if "is_extra" in self.fields:
            self.fields["is_extra"].initial = False
            self.fields["is_extra"].required = False

        if not getattr(self.instance, "is_sub_task", False):
            self.fields["jira_key"].required = True
            self.fields["jira_key"].help_text = "Kartın bağlı olduğu Jira iş anahtarı (zorunlu)."

        if self.instance.pk and self.instance.jira_key:
            self.fields["jira_key"].widget.attrs["readonly"] = "readonly"

        # Programmer restrictions (PLAN.md §8):
        if user and getattr(user, "role_level", 1) == 3:
            if self.instance.pk and self.instance.assignee and self.instance.assignee != user:
                self.fields["assignee"].disabled = True
            # Sprint ataması PM/admin onayı gerektirir (PLAN.md §6.5).
            self.fields["sprint"].disabled = True
            self.fields["sprint"].help_text = (
                "Sprint ataması proje yöneticisi onayı gerektirir. "
                "Sprint panosundaki 'Sprint'e Ekle' ile talep oluşturabilirsiniz."
            )

    def clean(self):
        cleaned_data = super().clean()
        jira_key = cleaned_data.get("jira_key") or getattr(self.instance, "jira_key", "")
        if not jira_key and not getattr(self.instance, "is_sub_task", False):
            raise forms.ValidationError("Tüm kartlar Jira ile bağlı olmak zorundadır. Bir Jira iş anahtarı belirtilmelidir.")

        # Ensure title and description are strictly sourced from Jira
        proj = getattr(self.instance, "project", None)
        if proj and jira_key:
            issue = JiraIssue.objects.filter(project=proj, jira_key=jira_key).first()
            if issue:
                cleaned_data["title"] = issue.summary or cleaned_data.get("title") or jira_key
                cleaned_data["description"] = issue.description or ""
                self.instance.title = cleaned_data["title"]
                self.instance.description = cleaned_data["description"]
                self.instance.jira_key = jira_key
                self.instance.jira_issue_id = int(issue.jira_id) if str(issue.jira_id).isdigit() else None
                self.instance.is_extra = False

        diff = cleaned_data.get("difficulty_level")
        # Enforce initial_difficulty_level preservation
        if diff and not self.instance.initial_difficulty_level:
            self.instance.initial_difficulty_level = diff

        # If adding to a sprint, zorluk derecesi zorunlu (PLAN.md §6.5)
        sprint = cleaned_data.get("sprint")
        if sprint:
            if proj and sprint.project_id != proj.id:
                raise forms.ValidationError("Seçilen sprint bu projeye ait değildir.")
            if not diff:
                raise forms.ValidationError("Sprint'e eklenecek bir kartın zorluk derecesi (Fibonacci) girilmesi zorunludur.")

        return cleaned_data

    def clean_jira_key(self):
        jira_key = self.cleaned_data.get("jira_key") or ""
        if not jira_key:
            if not getattr(self.instance, "is_sub_task", False):
                raise forms.ValidationError("Jira iş anahtarı (jira_key) zorunludur. Jiraya bağlı olmayan kart oluşturulamaz.")
            return ""

        jira_key = jira_key.strip()
        proj = getattr(self.instance, "project", None)
        if proj:
            issue = JiraIssue.objects.filter(project=proj, jira_key=jira_key).first()
            if issue is None and proj.jira_connection:
                from .services import JiraService

                service = JiraService()
                try:
                    issue_data = service.get_project_issue(proj, jira_key)
                    issue, _ = JiraIssue.objects.update_or_create(
                        project=proj,
                        jira_id=issue_data["id"],
                        defaults={
                            "jira_key": issue_data["key"],
                            "summary": issue_data.get("summary", ""),
                            "description": issue_data.get("description", ""),
                            "status_id": issue_data.get("status_id"),
                            "status_key": issue_data.get("status_key"),
                            "assignee": issue_data.get("assignee"),
                            "reporter": issue_data.get("reporter"),
                            "created": issue_data.get("created", ""),
                            "updated": issue_data.get("updated", ""),
                            "sprint": issue_data.get("sprint"),
                            "epic_key": issue_data.get("epic_key"),
                            "blocks": issue_data.get("blocks", []),
                            "blocked_by": issue_data.get("blocked_by", []),
                        },
                    )
                except Exception:
                    pass
                finally:
                    service.close()

            if issue is None:
                raise forms.ValidationError("Bu projede böyle bir Jira issue yok.")
            self.instance.jira_issue_id = int(issue.jira_id) if str(issue.jira_id).isdigit() else None
            self.instance.title = issue.summary or jira_key
            self.instance.description = issue.description or ""
            self.instance.is_extra = False
        return jira_key


class SprintForm(forms.ModelForm):
    class Meta:
        model = Sprint
        fields = ["name", "capacity", "start_date", "duration", "team_members", "status"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "autofocus": True, "placeholder": "Sprint 1"}),
            "capacity": forms.NumberInput(attrs={"class": "form-control", "min": "1", "placeholder": "Örn: 40, 60, 100..."}),
            "start_date": forms.DateInput(attrs={"type": "date", "class": "form-control"}),
            "duration": forms.Select(attrs={"class": "form-control"}),
            "team_members": forms.SelectMultiple(attrs={"class": "form-control"}),
            "status": forms.Select(attrs={"class": "form-control"}),
        }
        labels = {
            "capacity": "Hedeflenen Kapasite (Zorluk Puanı)",
        }
        help_texts = {
            "capacity": "Sprint süresinden ve haftasından bağımsız toplam puan hedefi. Boş bırakılırsa geçmiş ortalama baz alınır.",
        }

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        if project:
            from django.db.models import Q
            self.fields["team_members"].queryset = User.objects.filter(
                Q(project=project) | Q(project_memberships__project=project) | Q(created_projects=project) | Q(is_superuser=True)
            ).distinct().order_by("username")


class IssueRequestForm(forms.ModelForm):
    """Programmer difficulty change or split request (PLAN.md §7)."""

    class Meta:
        model = IssueRequest
        fields = ["type", "reason", "requested_difficulty", "description"]
        widgets = {
            "type": forms.Select(attrs={"class": "form-control"}),
            "reason": forms.Select(attrs={"class": "form-control"}),
            "requested_difficulty": forms.Select(choices=FIBONACCI_DIFFICULTIES, attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Talep gerekçesi..."}),
        }


class SubTaskForm(forms.ModelForm):
    """Sub-task creation when splitting a card (PLAN.md §7)."""

    class Meta:
        model = KanbanCard
        fields = ["title", "description", "difficulty_level", "assignee"]
        widgets = {
            "title": forms.TextInput(attrs={"class": "form-control", "autofocus": True, "placeholder": "Alt Görev Başlığı"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "difficulty_level": forms.Select(choices=ADMIN_PM_DIFFICULTIES, attrs={"class": "form-control"}),
            "assignee": forms.Select(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        if project:
            from django.db.models import Q
            self.fields["assignee"].queryset = User.objects.filter(
                Q(project=project) | Q(project_memberships__project=project) | Q(created_projects=project) | Q(is_superuser=True)
            ).distinct().order_by("username")


class StatusMappingForm(forms.ModelForm):
    """Maps a KanbanColumn (app status) to a Jira status (optional)."""

    class Meta:
        model = StatusMapping
        fields = ["jira_status", "transfer_to_jira", "is_primary", "position"]
        labels = {
            "jira_status": "Jira Statüsü",
            "transfer_to_jira": "Jira Statüsünü Aktar (Statü Geçişi Yap)",
            "is_primary": "Birincil Hedef (Bu kolona taşındığında Jira'da bu statüye geçilir)",
            "position": "Sıra",
        }
        widgets = {
            "jira_status": forms.Select(attrs={"class": "form-control"}),
            "transfer_to_jira": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_primary": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "position": forms.NumberInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["jira_status"].required = False
        self.fields["jira_status"].empty_label = "--- Jira Statüsü Seçin (Opsiyonel) ---"
        self.fields["transfer_to_jira"].help_text = "İşaret kaldırıldığında ('Jira statüsünü aktarma'), kart bu kolona taşındığında Jira'da durum güncellenmez."
        self.fields["is_primary"].help_text = "Bir kolona birden fazla Jira statüsü eşlendiğinde, kart kolona taşındığında Jira'da geçilecek birincil hedefi belirler."
        self.fields["jira_status"].queryset = JiraStatus.objects.filter(is_hidden=False).order_by("name")


class ProjectTicketForm(forms.ModelForm):
    """Kanban Project Manager uygulaması için hata veya geliştirme talebi oluşturma/düzenleme formu."""

    class Meta:
        model = ProjectTicket
        fields = ["ticket_type", "title", "description", "priority", "assignee"]
        labels = {
            "ticket_type": "Talep Türü",
            "title": "Başlık / Konu",
            "description": "Detaylı Açıklama (Hata adımları, beklenen durum veya istek detayları)",
            "priority": "Öncelik",
            "assignee": "Atanan Geliştirici (Opsiyonel)",
        }
        widgets = {
            "ticket_type": forms.Select(attrs={"class": "form-control"}),
            "title": forms.TextInput(attrs={"class": "form-control", "placeholder": "Örn: Giriş yaparken hata alınıyor veya Yeni raporlama ekranı", "autofocus": True}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 5, "placeholder": "Ayrıntılı açıklama yazın..."}),
            "priority": forms.Select(attrs={"class": "form-control"}),
            "assignee": forms.Select(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, user=None, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assignee"].required = False
        self.fields["assignee"].empty_label = "--- Henüz Atanmadı ---"
        self.fields["assignee"].queryset = User.objects.filter(is_active=True).order_by("username")


class TicketCommentForm(forms.ModelForm):
    """Talep altına mesaj / yorum ekleme formu."""

    class Meta:
        model = TicketComment
        fields = ["message", "attachment"]
        labels = {
            "message": "Mesajınız",
            "attachment": "Ek Dosya / Ekran Görüntüsü (Opsiyonel)",
        }
        widgets = {
            "message": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "İşle ilgili görüşünüzü, sorunuzu veya geliştirme durumu notunuzu yazın...",
                }
            ),
            "attachment": forms.FileInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["attachment"].required = False


class CardCommentForm(forms.ModelForm):
    """Jira işi / Kanban kartı altına değerlendirme/yorum ekleme ve düzenleme formu."""

    class Meta:
        model = CardComment
        fields = ["comment"]
        labels = {
            "comment": "Değerlendirme / Yorum",
        }
        widgets = {
            "comment": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "İşle ilgili teknik değerlendirme, not veya yorumunuzu yazın...",
                }
            ),
        }


class TicketStatusUpdateForm(forms.Form):
    """Talebin durumunu güncelleme ve çözüm notu ekleme formu."""

    status = forms.ChoiceField(
        choices=ProjectTicket.STATUS_CHOICES,
        label="Yeni Durum",
        widget=forms.Select(attrs={"class": "form-control"}),
    )
    resolution_notes = forms.CharField(
        label="Çözüm / Değişiklik Notu",
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": "Durum değişikliği ile ilgili açıklama (opsiyonel)...",
            }
        ),
    )


class TicketAttachmentForm(forms.ModelForm):
    """Ek dosya / resim yükleme formu."""

    class Meta:
        model = TicketAttachment
        fields = ["file"]
        labels = {
            "file": "Dosya veya Ekran Görüntüsü Seçin",
        }
        widgets = {
            "file": forms.FileInput(attrs={"class": "form-control"}),
        }


class ThemeForm(forms.ModelForm):
    """Yönetici tarafından yeni tema ekleme veya düzenleme formu."""

    class Meta:
        model = Theme
        fields = [
            "name",
            "code",
            "is_active",
            "is_default",
            "bg_color",
            "bg_soft",
            "card_bg",
            "card_hover",
            "border_color",
            "text_color",
            "text_muted",
            "primary_color",
            "primary_hover",
        ]
        labels = {
            "name": "Tema Adı",
            "code": "Tema Kodu (Tekil)",
            "is_active": "Aktif (Kullanıma Açık)",
            "is_default": "Varsayılan Tema Olarak Belirle",
            "bg_color": "Ana Sayfa Arka Planı (--bg)",
            "bg_soft": "Üst Menü / Yumuşak Arka Plan (--bg-soft)",
            "card_bg": "Pano & Kart Arka Planı (--card)",
            "card_hover": "Kart Hover / Vurgu Arka Planı (--card-hover)",
            "border_color": "Çerçeve / Kenarlık Rengi (--border)",
            "text_color": "Ana Metin Rengi (--text)",
            "text_muted": "Açıklama / Soluk Metin Rengi (--muted)",
            "primary_color": "Birincil Vurgu & Buton Rengi (--primary)",
            "primary_hover": "Birincil Hover Rengi (--primary-hover)",
        }
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Örn: Gün Batımı", "autofocus": True}),
            "code": forms.TextInput(attrs={"class": "form-control", "placeholder": "Örn: sunset"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "is_default": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "bg_color": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#0f172a"}),
            "bg_soft": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#1e293b"}),
            "card_bg": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#1e293b"}),
            "card_hover": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#243449"}),
            "border_color": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#334155"}),
            "text_color": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#e2e8f0"}),
            "text_muted": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#94a3b8"}),
            "primary_color": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#6366f1"}),
            "primary_hover": forms.TextInput(attrs={"class": "form-control color-text", "placeholder": "#4f46e5"}),
        }

