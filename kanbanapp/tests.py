import datetime
import json
import re
from django.contrib.auth import get_user_model
from django.test import Client
from django.test.utils import override_settings
from django.test.runner import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import (
    ActivityLog,
    JiraConnection,
    JiraIssue,
    JiraStatus,
    KanbanCard,
    KanbanColumn,
    Project,
    ProjectTicket,
    Role,
    Sprint,
    StatusMapping,
    TicketAttachment,
    TicketComment,
)

User = get_user_model()


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class KanbanBoardTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="badmin", password="pass12345")
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(key="BRD", name="Board Test", created_by=self.user)
        self.col = KanbanColumn.objects.create(project=self.project, name="To Do", status_type="custom", position=0)

    def test_board_view_renders_with_columns_and_cards(self):
        col = KanbanColumn.objects.create(project=self.project, name="To Do", status_type="custom", position=0)
        KanbanColumn.objects.create(project=self.project, name="Done", status_type="custom", position=1)
        KanbanCard.objects.create(project=self.project, column=col, title="First Task", is_extra=True)
        KanbanCard.objects.create(project=self.project, column=col, title="Second Task", is_extra=True)

        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'class="board"', resp.content)
        self.assertIn(b"To Do", resp.content)
        self.assertIn(b"First Task", resp.content)
        self.assertIn(b"Second Task", resp.content)
        self.assertIn(b"Yeni Kart Ekle", resp.content)
        self.assertIn(b'draggable="true"', resp.content)
        self.assertIn(b"cardMoveModal", resp.content)
        self.assertIn(b"col-drag-handle", resp.content)
        self.assertIn(b"columns/reorder", resp.content)

    def test_board_config_urls_resolve_and_move_persists(self):
        from django.urls import resolve

        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        cfg = resp.context["board_config"]
        self.assertEqual(resolve(cfg["reorderCardsUrl"]).url_name, "kanban_cards_reorder")
        self.assertEqual(resolve(cfg["reorderColumnsUrl"]).url_name, "kanban_columns_reorder")

        # The JS file expects a #board-config JSON island with these keys.
        self.assertContains(resp, 'id="board-config"')
        island = re.search(rb'<script id="board-config" type="application/json">(.*?)</script>', resp.content, re.S)
        self.assertIsNotNone(island)
        island_cfg = json.loads(island.group(1).decode())
        for key in ("reorderCardsUrl", "reorderColumnsUrl", "moveCardBase", "hasJira", "canReorderColumns"):
            self.assertIn(key, island_cfg)

        card = KanbanCard.objects.create(project=self.project, column=self.col, title="Move me", is_extra=True)
        target = KanbanColumn.objects.create(project=self.project, name="Doing", status_type="custom", position=1)

        # JS builds: moveCardBase + cardId + "/move/" — must be a valid URL (no empty segments).
        move_url = cfg["moveCardBase"] + str(card.id) + "/move/"
        self.assertEqual(resolve(move_url).url_name, "kanban_card_move")

        post = self.client.post(
            move_url, {"column_id": target.id, "position": 0, "skip_jira_sync": "0"}
        )
        self.assertEqual(post.status_code, 302)
        card.refresh_from_db()
        self.assertEqual(card.column_id, target.id)

    def test_column_and_card_crud_flow(self):
        col_resp = self.client.post(
            reverse("kanban_column_create", kwargs={"project_id": self.project.id}),
            {"name": "Backlog", "status_type": "custom", "position": 0},
        )
        self.assertEqual(col_resp.status_code, 302)
        col = KanbanColumn.objects.get(name="Backlog")

        JiraIssue.objects.create(project=self.project, jira_id="10001", jira_key="BRD-1", summary="Task One")
        self.client.post(
            reverse("kanban_card_create", kwargs={"project_id": self.project.id}),
            {"column": col.id, "jira_key": "BRD-1"},
        )
        self.assertEqual(KanbanCard.objects.count(), 1)
        self.assertEqual(KanbanCard.objects.first().jira_key, "BRD-1")
        self.assertEqual(KanbanCard.objects.first().title, "Task One")

        self.client.post(
            reverse("kanban_card_edit", kwargs={"project_id": self.project.id, "card_id": 1}),
            {"column": col.id, "jira_key": "BRD-1", "difficulty_level": 3},
        )
        self.assertEqual(KanbanCard.objects.first().difficulty_level, 3)

        self.client.post(
            reverse("kanban_card_delete", kwargs={"project_id": self.project.id, "card_id": 1}),
        )
        self.assertEqual(KanbanCard.objects.count(), 0)

        self.client.post(
            reverse("kanban_column_edit", kwargs={"project_id": self.project.id, "column_id": 1}),
            {"name": "Backlog Renamed", "status_type": "custom", "position": 0},
        )
        self.assertTrue(KanbanColumn.objects.filter(name="Backlog Renamed").exists())

        self.client.post(
            reverse("kanban_column_delete", kwargs={"project_id": self.project.id, "column_id": 1}),
        )
        self.assertFalse(KanbanColumn.objects.filter(name="Backlog Renamed").exists())

    def test_board_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/login/", resp["Location"])

    def test_card_linked_to_jira_issue(self):
        issue = JiraIssue.objects.create(project=self.project, jira_id="10000", jira_key="BRD-1")
        resp = self.client.post(
            reverse("kanban_card_create", kwargs={"project_id": self.project.id}),
            {"column": self.col.id, "title": "Linked Task", "description": "d", "jira_key": "BRD-1"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(KanbanCard.objects.count(), 1)
        card = KanbanCard.objects.first()
        self.assertEqual(card.jira_issue_id, int(issue.jira_id))
        self.assertEqual(card.jira_key, "BRD-1")

    def test_unknown_jira_key_rejected(self):
        resp = self.client.post(
            reverse("kanban_card_create", kwargs={"project_id": self.project.id}),
            {"column": self.col.id, "title": "Ghost", "description": "d", "jira_key": "NOPE-999"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Bu projede böyle bir Jira issue yok.")
        self.assertEqual(KanbanCard.objects.count(), 0)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class StatusMappingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="badmin", password="pass12345")
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(key="BRD", name="Board Test", created_by=self.user)
        self.col = KanbanColumn.objects.create(project=self.project, name="To Do", status_type="custom", position=0)
        self.jira_status = JiraStatus.objects.create(jira_status_key="inprogress", name="In Progress")

    def test_create_status_mapping(self):
        resp = self.client.post(
            reverse("status_mapping_create", kwargs={"project_id": self.project.id, "column_id": self.col.id}),
            {"jira_status": self.jira_status.id, "position": 0},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse("board", kwargs={"project_id": self.project.id}))
        mapping = StatusMapping.objects.get(app_status=self.col)
        self.assertEqual(mapping.jira_status_id, self.jira_status.id)

    def test_create_without_jira_status(self):
        resp = self.client.post(
            reverse("status_mapping_create", kwargs={"project_id": self.project.id, "column_id": self.col.id}),
            {"jira_status": "", "position": 0},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(StatusMapping.objects.filter(app_status=self.col, jira_status__isnull=True).exists())

    def test_edit_status_mapping(self):
        StatusMapping.objects.create(project=self.project, app_status=self.col, jira_status=self.jira_status)
        other = JiraStatus.objects.create(jira_status_key="done", name="Done")
        resp = self.client.post(
            reverse("status_mapping_edit", kwargs={"project_id": self.project.id, "mapping_id": 1}),
            {"jira_status": other.id, "position": 5},
        )
        self.assertEqual(resp.status_code, 302)
        mapping = StatusMapping.objects.get(app_status=self.col)
        self.assertEqual(mapping.jira_status_id, other.id)
        self.assertEqual(mapping.position, 5)

    def test_delete_status_mapping(self):
        StatusMapping.objects.create(project=self.project, app_status=self.col, jira_status=self.jira_status)
        resp = self.client.post(
            reverse("status_mapping_delete", kwargs={"project_id": self.project.id, "mapping_id": 1}),
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(StatusMapping.objects.filter(app_status=self.col).exists())

    def test_board_shows_status_mapping(self):
        StatusMapping.objects.create(project=self.project, app_status=self.col, jira_status=self.jira_status)
        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"In Progress", resp.content)

    def test_duplicate_mapping_rejected(self):
        StatusMapping.objects.create(project=self.project, app_status=self.col, jira_status=self.jira_status)
        resp = self.client.post(
            reverse("status_mapping_create", kwargs={"project_id": self.project.id, "column_id": self.col.id}),
            {"jira_status": self.jira_status.id, "position": 1},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "zaten bir eşleme")
        self.assertEqual(StatusMapping.objects.filter(app_status=self.col).count(), 1)

    def test_status_mapping_requires_permission(self):
        programmer_role, _ = Role.objects.get_or_create(
            name="Proje Programcısı", slug="programmer", level=Role.LEVEL_PROGRAMMER, defaults={"description": "test"}
        )
        programmer = User.objects.create_user(
            username="prog", password="pass12345", email="p@e.com", role=programmer_role
        )
        self.client.logout()
        self.client.force_login(programmer)
        resp = self.client.get(
            reverse("status_mapping_create", kwargs={"project_id": self.project.id, "column_id": self.col.id})
        )
        self.assertEqual(resp.status_code, 403)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class BugFixesAndPermissionsTests(TestCase):
    def setUp(self):
        self.admin_role = Role.objects.create(name="Admin", slug="admin", level=Role.LEVEL_ADMIN)
        self.pm_role = Role.objects.create(name="Proje Yöneticisi", slug="pm", level=Role.LEVEL_PROJECT_MANAGER)
        self.prog_role = Role.objects.create(name="Proje Programcısı", slug="prog", level=Role.LEVEL_PROGRAMMER)
        self.viewer_role = Role.objects.create(name="İzleyici", slug="viewer", level=Role.LEVEL_VIEWER)

        self.admin = User.objects.create_superuser(username="admin", password="p", email="a@e.com", role=self.admin_role)
        self.pm = User.objects.create_user(username="pm_user", password="p", email="pm@e.com", role=self.pm_role)
        self.project = Project.objects.create(key="PRJ", name="Project 1", created_by=self.pm)
        self.prog = User.objects.create_user(username="prog_user", password="p", email="pr@e.com", role=self.prog_role, project=self.project)
        self.viewer = User.objects.create_user(username="viewer_user", password="p", email="v@e.com", role=self.viewer_role)

        self.col = KanbanColumn.objects.create(project=self.project, name="Todo", status_type="custom", position=0)
        self.client = Client()

    def test_encrypted_char_field_roundtrip(self):
        from .models import JiraConnection
        conn = JiraConnection.objects.create(
            name="Test Jira", host="https://jira.example.com", username="admin", password="super_secret_password"
        )
        loaded = JiraConnection.objects.get(id=conn.id)
        self.assertEqual(loaded.password, "super_secret_password")

    def test_project_edit_preserves_key(self):
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse("project_edit", kwargs={"project_id": self.project.id}),
            {"name": "Project 1 Updated", "key": "PRJ", "description": "new desc"},
        )
        self.assertEqual(resp.status_code, 302)
        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Project 1 Updated")

    def test_project_create_and_edit_with_jira_connection(self):
        from .models import JiraConnection

        conn = JiraConnection.objects.create(name="Dev Jira", host="https://jira.dev.lan", username="u", password="p", created_by=self.admin)
        self.client.force_login(self.admin)
        create_resp = self.client.post(
            reverse("project_create"),
            {"name": "New Jira Project", "key": "NJP", "description": "desc", "jira_connection": conn.id},
        )
        self.assertEqual(create_resp.status_code, 302)
        njp = Project.objects.get(key="NJP")
        self.assertEqual(njp.jira_connection_id, conn.id)

        # Edit and remove / switch connection
        edit_resp = self.client.post(
            reverse("project_edit", kwargs={"project_id": njp.id}),
            {"name": "New Jira Project", "key": "NJP", "description": "desc", "jira_connection": ""},
        )
        self.assertEqual(edit_resp.status_code, 302)
        njp.refresh_from_db()
        self.assertIsNone(njp.jira_connection)

        # View board of project without jira: banner is displayed
        board_resp = self.client.get(reverse("board", kwargs={"project_id": njp.id}))
        self.assertEqual(board_resp.status_code, 200)
        self.assertContains(board_resp, "Bu Projeye Bağlı Bir Jira Bulunmuyor")

    def test_context_processor_current_user_no_crash(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.status_code, 200)
        # Verify current_user renders without lambda argument error
        self.assertTrue(resp.context["is_admin"])
        self.assertTrue(resp.context["can_manage_jira"])
        self.assertEqual(resp.context["role_level"], 1)

    def test_programmer_can_view_board_and_create_card(self):
        self.client.force_login(self.prog)
        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Yeni Kart Ekle", resp.content)

        JiraIssue.objects.create(project=self.project, jira_id="99001", jira_key="PRJ-1", summary="Prog Task")
        card_resp = self.client.post(
            reverse("kanban_card_create", kwargs={"project_id": self.project.id}),
            {"column": self.col.id, "jira_key": "PRJ-1"},
        )
        self.assertEqual(card_resp.status_code, 302)
        self.assertEqual(KanbanCard.objects.filter(jira_key="PRJ-1").count(), 1)

    def test_viewer_can_view_board_but_cannot_create_card(self):
        self.client.force_login(self.viewer)
        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn(b"Yeni Kart Ekle", resp.content)

        card_resp = self.client.post(
            reverse("kanban_card_create", kwargs={"project_id": self.project.id}),
            {"column": self.col.id, "title": "Unauthorized Task", "description": "d", "is_extra": True},
        )
        self.assertEqual(card_resp.status_code, 403)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class SprintAndCardWorkflowTests(TestCase):
    def setUp(self):
        self.admin_role = Role.objects.create(name="Admin", slug="admin", level=Role.LEVEL_ADMIN)
        self.pm_role = Role.objects.create(name="Proje Yöneticisi", slug="pm", level=Role.LEVEL_PROJECT_MANAGER)
        self.prog_role = Role.objects.create(name="Proje Programcısı", slug="prog", level=Role.LEVEL_PROGRAMMER)

        self.pm = User.objects.create_user(username="pm_lead", password="p", email="pm@e.com", role=self.pm_role)
        self.project = Project.objects.create(key="SPR", name="Sprint Project", created_by=self.pm)
        self.prog = User.objects.create_user(username="prog_dev", password="p", email="dev@e.com", role=self.prog_role, project=self.project)

        self.col_todo = KanbanColumn.objects.create(project=self.project, name="To Do", status_type="custom", position=0)
        self.col_done = KanbanColumn.objects.create(project=self.project, name="Done", status_type="custom", position=1)

        self.client = Client()

    def test_sprint_crud_and_capacity(self):
        self.client.force_login(self.pm)
        create_resp = self.client.post(
            reverse("sprint_create", kwargs={"project_id": self.project.id}),
            {"name": "Sprint 1", "duration": "2_hafta", "status": "planning"},
        )
        self.assertEqual(create_resp.status_code, 302)
        from .models import Sprint
        sprint = Sprint.objects.get(name="Sprint 1")
        self.assertEqual(sprint.duration, "2_hafta")

        # Add cards to sprint
        card1 = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Task 1", difficulty_level=8, sprint=sprint)
        card2 = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Task 2", difficulty_level=13, sprint=sprint)

        self.assertEqual(sprint.total_difficulty, 21)
        self.assertEqual(sprint.default_capacity, 40)
        self.assertTrue(sprint.is_under_capacity)  # 21/40 = 52% < 75%

        # Sprint board view
        board_resp = self.client.get(reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(board_resp.status_code, 200)
        self.assertIn(b"Sprint 1", board_resp.content)
        self.assertIn(b"Task 1", board_resp.content)
        self.assertIn(b"container-fluid", board_resp.content)

        # Standard board view
        kanban_resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(kanban_resp.status_code, 200)
        self.assertIn(b"container-fluid", kanban_resp.content)

    def test_sprint_custom_numerical_capacity(self):
        from .models import Sprint
        self.client.force_login(self.pm)

        # 1. Create sprint with custom numerical capacity (independent of duration)
        create_resp = self.client.post(
            reverse("sprint_create", kwargs={"project_id": self.project.id}),
            {"name": "Sprint Bağımsız Kapasite", "capacity": "25", "duration": "1_hafta", "status": "active"},
        )
        self.assertEqual(create_resp.status_code, 302)
        sprint = Sprint.objects.get(name="Sprint Bağımsız Kapasite")
        self.assertEqual(sprint.capacity, 25)
        self.assertTrue(sprint.has_custom_capacity)
        self.assertEqual(sprint.default_capacity, 25)

        # 2. Add tasks with total difficulty 20 (20/25 = 80%)
        card = KanbanCard.objects.create(
            project=self.project, column=self.col_todo, title="Özel İş", difficulty_level=20, sprint=sprint
        )
        self.assertEqual(sprint.total_difficulty, 20)
        self.assertEqual(sprint.capacity_percentage, 80)
        self.assertFalse(sprint.is_under_capacity)
        self.assertFalse(sprint.is_over_capacity)

        # 3. Edit sprint capacity to 15 (now 20/15 = 133% -> over capacity)
        edit_resp = self.client.post(
            reverse("sprint_edit", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}),
            {"name": "Sprint Bağımsız Kapasite", "capacity": "15", "duration": "4_hafta", "status": "active"},
        )
        self.assertEqual(edit_resp.status_code, 302)
        sprint.refresh_from_db()
        self.assertEqual(sprint.capacity, 15)
        self.assertEqual(sprint.default_capacity, 15)
        self.assertTrue(sprint.is_over_capacity)

        # 4. Check sprint board view reflects custom capacity and warning
        board_resp = self.client.get(reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(board_resp.status_code, 200)
        self.assertIn("Hedeflenen Kapasite: <strong>15</strong>", board_resp.content.decode("utf-8"))
        self.assertIn("belirlenen kapasite hedefini", board_resp.content.decode("utf-8"))
        self.assertIn("Kapasiteyi Değiştir", board_resp.content.decode("utf-8"))

    def test_programmer_cannot_see_planning_sprints(self):
        from .models import Sprint

        planning = Sprint.objects.create(project=self.project, name="Gelecek Sprint", status=Sprint.STATUS_PLANNING)
        Sprint.objects.create(project=self.project, name="Aktif Sprint", status=Sprint.STATUS_ACTIVE)

        self.client.force_login(self.prog)
        resp = self.client.get(reverse("sprints", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, "Gelecek Sprint")
        self.assertContains(resp, "Aktif Sprint")

        board_resp = self.client.get(
            reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": planning.id})
        )
        self.assertEqual(board_resp.status_code, 403)

        # PM planlama sprintini görebilir
        self.client.force_login(self.pm)
        pm_resp = self.client.get(reverse("sprints", kwargs={"project_id": self.project.id}))
        self.assertContains(pm_resp, "Gelecek Sprint")

    def test_programmer_sprint_add_creates_approval_request(self):
        from .models import IssueRequest, Sprint

        sprint = Sprint.objects.create(project=self.project, name="Onay Sprint", status=Sprint.STATUS_ACTIVE)
        card = KanbanCard.objects.create(
            project=self.project, column=self.col_todo, title="Onay Bekleyen Kart", difficulty_level=5
        )
        self.client.force_login(self.prog)

        resp = self.client.post(
            reverse("sprint_add_card", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}),
            {"card_id": card.id},
        )
        self.assertEqual(resp.status_code, 302)

        card.refresh_from_db()
        self.assertIsNone(card.sprint_id)
        req_obj = IssueRequest.objects.get(card=card, type=IssueRequest.TYPE_SPRINT_ADD)
        self.assertEqual(req_obj.status, IssueRequest.STATUS_PENDING)
        self.assertEqual(req_obj.requested_sprint_id, sprint.id)
        self.assertEqual(req_obj.requested_by, self.prog)

        # Aynı kart için ikinci kez talep oluşturulmaz
        self.client.post(
            reverse("sprint_add_card", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}),
            {"card_id": card.id},
        )
        self.assertEqual(
            IssueRequest.objects.filter(card=card, type=IssueRequest.TYPE_SPRINT_ADD).count(), 1
        )

    def test_pm_approves_sprint_add_request(self):
        from .models import IssueRequest, Sprint

        sprint = Sprint.objects.create(project=self.project, name="Onay Sprint 2", status=Sprint.STATUS_ACTIVE)
        card = KanbanCard.objects.create(
            project=self.project, column=self.col_todo, title="Sprint Onay Kartı", difficulty_level=5
        )
        req_obj = IssueRequest.objects.create(
            project=self.project,
            card=card,
            type=IssueRequest.TYPE_SPRINT_ADD,
            requested_sprint=sprint,
            requested_by=self.prog,
            status=IssueRequest.STATUS_PENDING,
        )
        self.client.force_login(self.pm)
        resp = self.client.post(
            reverse(
                "issue_request_action",
                kwargs={"project_id": self.project.id, "request_id": req_obj.id, "action": "approve"},
            )
        )
        self.assertEqual(resp.status_code, 302)
        req_obj.refresh_from_db()
        self.assertEqual(req_obj.status, IssueRequest.STATUS_APPROVED)
        card.refresh_from_db()
        self.assertEqual(card.sprint_id, sprint.id)

    def test_programmer_card_form_sprint_field_disabled(self):
        from .forms import KanbanCardForm

        form = KanbanCardForm(project=self.project, user=self.prog)
        self.assertTrue(form.fields["sprint"].disabled)

        pm_form = KanbanCardForm(project=self.project, user=self.pm)
        self.assertFalse(pm_form.fields["sprint"].disabled)

    def test_sprint_load_and_completion_colors_and_metrics(self):
        from .models import Sprint
        self.client.force_login(self.pm)

        sprint = Sprint.objects.create(
            project=self.project,
            name="Sprint Metrik Testi",
            capacity=40,
            duration="2_hafta",
            status="active",
        )
        # Task 1: Devam eden iş (15 puan, To Do)
        KanbanCard.objects.create(
            project=self.project, column=self.col_todo, title="Yapılacak İş", difficulty_level=15, sprint=sprint
        )
        # Task 2: Tamamlanan iş (15 puan, Done)
        KanbanCard.objects.create(
            project=self.project, column=self.col_done, title="Tamamlanan İş", difficulty_level=15, sprint=sprint
        )

        # 1. Metrik Doğrulamaları
        self.assertEqual(sprint.total_difficulty, 30)
        self.assertEqual(sprint.completed_difficulty, 15)
        self.assertEqual(sprint.capacity_percentage, 75)  # 30/40 = %75 doluluk
        self.assertEqual(sprint.completion_percentage, 50)  # 15/30 = %50 bitme
        self.assertEqual(sprint.completed_cards_count, 1)
        self.assertEqual(sprint.total_cards_count, 2)

        # 2. Renk Sınıfı: Doluluk için YEŞİL KULLANILMAMALI (Mavi olmalı)
        self.assertEqual(sprint.load_progress_class, "progress-load-normal")
        self.assertNotIn("ok", sprint.load_progress_class)

        # 3. Sprint Panosu Ekranı (sprint_board) Kontrolü
        board_resp = self.client.get(reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(board_resp.status_code, 200)
        content_board = board_resp.content.decode("utf-8")
        self.assertIn("Doluluk Oranı", content_board)
        self.assertIn("Bitme Oranı", content_board)
        self.assertIn("progress-load-normal", content_board)
        self.assertIn("progress-completion", content_board)

        # 4. Sprintler Listesi Ekranı (sprints) Kontrolü
        sprints_resp = self.client.get(reverse("sprints", kwargs={"project_id": self.project.id}))
        self.assertEqual(sprints_resp.status_code, 200)
        content_sprints = sprints_resp.content.decode("utf-8")
        self.assertIn("Doluluk Oranı", content_sprints)
        self.assertIn("Bitme Oranı", content_sprints)
        self.assertIn("progress-load-normal", content_sprints)
        self.assertIn("progress-completion", content_sprints)

        # 5. Dashboard Ekranı Kontrolü
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        content_dash = dash_resp.content.decode("utf-8")
        self.assertIn("Doluluk:", content_dash)
        self.assertIn("Bitme:", content_dash)
        self.assertIn("progress-completion", content_dash)

    def test_card_move_between_columns(self):
        card = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Movable Task")
        self.client.force_login(self.prog)
        move_resp = self.client.post(
            reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": card.id}),
            {"column_id": self.col_done.id},
        )
        self.assertEqual(move_resp.status_code, 302)
        card.refresh_from_db()
        self.assertEqual(card.column_id, self.col_done.id)

    def test_programmer_self_assign_and_cannot_unassign(self):
        card = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Unassigned Task")
        self.client.force_login(self.prog)

        # Self-assign
        resp = self.client.post(reverse("kanban_card_assign", kwargs={"project_id": self.project.id, "card_id": card.id}))
        self.assertEqual(resp.status_code, 302)
        card.refresh_from_db()
        self.assertEqual(card.assignee, self.prog)

        # Programmer cannot unassign
        resp2 = self.client.post(reverse("kanban_card_assign", kwargs={"project_id": self.project.id, "card_id": card.id}))
        card.refresh_from_db()
        self.assertEqual(card.assignee, self.prog)  # still assigned

    def test_issue_request_and_pm_approval(self):
        from .models import IssueRequest
        card = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Hard Task", difficulty_level=8, assignee=self.prog)
        self.client.force_login(self.prog)

        # Request difficulty change to 55 (PLAN.md §7: programmer only option)
        req_resp = self.client.post(
            reverse("card_request_create", kwargs={"project_id": self.project.id, "card_id": card.id}),
            {"type": IssueRequest.TYPE_DIFFICULTY, "reason": "too_hard", "requested_difficulty": 55, "description": "Too hard"},
        )
        self.assertEqual(req_resp.status_code, 302)
        req_obj = IssueRequest.objects.get(card=card)
        self.assertEqual(req_obj.requested_difficulty, 55)
        self.assertEqual(req_obj.status, IssueRequest.STATUS_PENDING)

        # PM approves request
        self.client.force_login(self.pm)
        action_resp = self.client.post(
            reverse("issue_request_action", kwargs={"project_id": self.project.id, "request_id": req_obj.id, "action": "approve"})
        )
        self.assertEqual(action_resp.status_code, 302)
        req_obj.refresh_from_db()
        self.assertEqual(req_obj.status, IssueRequest.STATUS_APPROVED)

        card.refresh_from_db()
        self.assertEqual(card.difficulty_level, 55)
        self.assertEqual(card.requested_difficulty_level, 55)

    def test_card_split_into_subtasks(self):
        card = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Big Feature", difficulty_level=34)
        self.client.force_login(self.pm)

        split_resp = self.client.post(
            reverse("card_split", kwargs={"project_id": self.project.id, "card_id": card.id}),
            {"title": "Subtask 1 - Frontend", "difficulty_level": 5, "description": "UI work"},
        )
        self.assertEqual(split_resp.status_code, 302)

        card.refresh_from_db()
        # PLAN.md §7: "Ana işin zorluk seviyesi bölünürken 0'a düşürülür."
        self.assertEqual(card.difficulty_level, 0)
        self.assertEqual(card.sub_tasks.count(), 1)
        sub = card.sub_tasks.first()
        self.assertEqual(sub.title, "Subtask 1 - Frontend")
        self.assertEqual(sub.difficulty_level, 5)
        self.assertTrue(sub.is_sub_task)

    def test_reports_view_and_csv_export(self):
        self.client.force_login(self.pm)
        KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Card 1", difficulty_level=5, initial_difficulty_level=3)
        report_resp = self.client.get(reverse("project_reports", kwargs={"project_id": self.project.id}))
        self.assertEqual(report_resp.status_code, 200)
        self.assertIn(b"Raporlar", report_resp.content)
        self.assertIn(b"Zorluk De\xc4\x9fi\xc5\x9fim & De\xc4\x9ferlendirme", report_resp.content)

        # CSV Export test
        csv_resp = self.client.get(reverse("export_cards_csv", kwargs={"project_id": self.project.id}))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertEqual(csv_resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn(b"Card 1", csv_resp.content)
        self.assertIn(b"SPR_cards.csv", csv_resp["Content-Disposition"].encode())

    def test_sprint_report_view_and_csv_export(self):
        from .models import Sprint
        sprint = Sprint.objects.create(project=self.project, name="Sprint Alpha", capacity=30, status="active")
        c1 = KanbanCard.objects.create(
            project=self.project, sprint=sprint, column=self.col_todo, title="Sprint Card 1", difficulty_level=5, assignee=self.prog
        )
        c2 = KanbanCard.objects.create(
            project=self.project, sprint=sprint, column=self.col_done, title="Sprint Card 2", difficulty_level=8, assignee=self.prog
        )
        self.client.force_login(self.pm)

        report_resp = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(report_resp.status_code, 200)
        self.assertIn(b"Sprint Raporu", report_resp.content)
        self.assertIn(b"Sprint Alpha", report_resp.content)
        self.assertIn(self.prog.username.encode(), report_resp.content)

        csv_resp = self.client.get(reverse("export_sprint_cards_csv", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertEqual(csv_resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn(b"Sprint Card 1", csv_resp.content)
        self.assertIn(b"Sprint Card 2", csv_resp.content)
        self.assertIn(b"Sprint Alpha", csv_resp["Content-Disposition"].encode())

    def test_admin_and_app_static_files_served(self):
        admin_css = self.client.get("/static/admin/css/base.css")
        self.assertEqual(admin_css.status_code, 200)

        app_css = self.client.get("/static/css/style.css")
        self.assertEqual(app_css.status_code, 200)

        admin_login = self.client.get("/admin/login/")
        self.assertEqual(admin_login.status_code, 200)

    def test_is_local_host_and_normalize_no_proxy(self):
        from .services import is_local_host, normalize_no_proxy
        import os

        # Test local detection
        self.assertTrue(is_local_host("http://localhost:8000"))
        self.assertTrue(is_local_host("https://127.0.0.1:443"))
        self.assertTrue(is_local_host("https://10.150.1.20:8443"))
        self.assertTrue(is_local_host("https://192.168.1.50"))
        self.assertTrue(is_local_host("https://jira.gelirler.gov.tr"))
        self.assertTrue(is_local_host("https://myhost.gib.gov.tr"))
        self.assertFalse(is_local_host("https://jira.atlassian.net"))

        # Test normalize_no_proxy
        orig_np = os.environ.get("NO_PROXY", "")
        try:
            os.environ["NO_PROXY"] = "*.example.local,10.*"
            normalize_no_proxy()
            self.assertIn(".example.local", os.environ["NO_PROXY"])
            self.assertIn("example.local", os.environ["NO_PROXY"])
        finally:
            os.environ["NO_PROXY"] = orig_np

    def test_format_jira_error(self):
        from .services import format_jira_error
        import requests
        from unittest.mock import MagicMock
        from jira.exceptions import JIRAError

        # JIRAError with 401
        resp = MagicMock()
        resp.status_code = 401
        err_401 = JIRAError(text="<html><head><title>Unauthorized (401)</title></head><body>Basic Authentication Failure</body></html>", status_code=401, response=resp)
        formatted_401 = format_jira_error(err_401)
        self.assertIn("401", formatted_401)
        self.assertIn("Yetkilendirme", formatted_401)

        # Timeout
        t_err = requests.exceptions.ReadTimeout("Connection timed out")
        self.assertIn("Zaman aşımı", format_jira_error(t_err))

        # Proxy error
        p_err = requests.exceptions.ProxyError("Cannot connect to proxy")
        self.assertIn("Proxy", format_jira_error(p_err))

    def test_jira_connection_form_preserves_password(self):
        from .models import JiraConnection
        from .forms import JiraConnectionForm

        conn = JiraConnection.objects.create(
            name="Jira Auth Test",
            host="https://jira.gelirler.gov.tr",
            username="testuser",
            password="OriginalSecretPassword",
        )

        # Submit form with empty password
        form = JiraConnectionForm(
            data={"name": "Jira Auth Test Updated", "host": "https://jira.gelirler.gov.tr", "username": "testuser", "password": ""},
            instance=conn,
        )
        self.assertTrue(form.is_valid())
        updated = form.save()
        self.assertEqual(updated.password, "OriginalSecretPassword")

    def test_jira_test_connection_view_with_mock(self):
        from unittest.mock import patch
        from .models import JiraConnection

        conn = JiraConnection.objects.create(
            name="Mock Jira",
            host="https://jira.example.local",
            username="mockuser",
            password="mockpassword",
            created_by=self.pm,
        )

        self.client.force_login(self.pm)

        # Test success flow
        with patch("kanbanapp.services.JiraClient.test_connection", return_value={"displayName": "Mock User", "name": "mockuser"}):
            resp = self.client.get(reverse("jira_test_connection", kwargs={"connection_id": conn.id}), follow=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Jira ba\xc4\x9flant\xc4\xb1s\xc4\xb1 ba\xc5\x9far\xc4\xb1l\xc4\xb1", resp.content)
            self.assertIn(b"Mock User", resp.content)

        # Test error flow
        with patch("kanbanapp.services.JiraClient.test_connection", side_effect=Exception("Sunucu bağlantısı koptu")):
            resp = self.client.get(reverse("jira_test_connection", kwargs={"connection_id": conn.id}), follow=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Jira ba\xc4\x9flant\xc4\xb1 hatas\xc4\xb1", resp.content)
            self.assertIn("Sunucu bağlantısı koptu".encode("utf-8"), resp.content)

    def test_register_view_roles_populated_and_user_created(self):
        admin = User.objects.create_user(username="admin_user_reg", password="p", email="adm_reg@e.com", role=self.admin_role)
        self.client.force_login(admin)

        # 1. GET /register/ - check roles in context and rendered HTML
        get_resp = self.client.get(reverse("register"))
        self.assertEqual(get_resp.status_code, 200)
        self.assertIn("roles", get_resp.context)
        self.assertTrue(len(get_resp.context["roles"]) > 0)
        self.assertIn(b"Proje Programc\xc4\xb1s\xc4\xb1", get_resp.content)

        # 2. POST /register/ - create user with role
        post_resp = self.client.post(
            reverse("register"),
            {
                "username": "new_developer",
                "email": "dev_new@example.com",
                "first_name": "Ahmet",
                "last_name": "Yılmaz",
                "password1": "SecurePass123",
                "password2": "SecurePass123",
                "role": str(self.prog_role.id),
            },
            follow=True,
        )
        self.assertEqual(post_resp.status_code, 200)
        created = User.objects.filter(username="new_developer").first()
        self.assertIsNotNone(created)
        self.assertEqual(created.email, "dev_new@example.com")
        self.assertEqual(created.role_id, self.prog_role.id)
        self.assertEqual(created.first_name, "Ahmet")
        self.assertEqual(created.last_name, "Yılmaz")

    def test_project_delete_with_cards_and_columns_no_500(self):
        # Create a dedicated project with columns, cards, sprint, and status mapping
        p = Project.objects.create(name="Project To Delete", key="DELPRJ", created_by=self.pm)
        col1 = KanbanColumn.objects.create(project=p, name="Col1", position=0)
        col2 = KanbanColumn.objects.create(project=p, name="Col2", position=1)
        card1 = KanbanCard.objects.create(project=p, column=col1, title="Card 1")
        card2 = KanbanCard.objects.create(project=p, column=col2, title="Card 2")
        StatusMapping.objects.create(project=p, app_status=col1, position=0)

        self.client.force_login(self.pm)
        resp = self.client.post(reverse("project_delete", kwargs={"project_id": p.id}), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Project.objects.filter(key="DELPRJ").exists())
        self.assertFalse(KanbanCard.objects.filter(id__in=[card1.id, card2.id]).exists())
        self.assertFalse(KanbanColumn.objects.filter(id__in=[col1.id, col2.id]).exists())
        self.assertIn(b"ba\xc5\x9far\xc4\xb1yla silindi", resp.content)

    def test_column_delete_with_cards_blocked(self):
        p = Project.objects.create(name="Col Delete Test", key="COLDEL", created_by=self.pm)
        col = KanbanColumn.objects.create(project=p, name="Busy Col", position=0)
        KanbanCard.objects.create(project=p, column=col, title="Busy Card")

        self.client.force_login(self.pm)
        resp = self.client.post(reverse("kanban_column_delete", kwargs={"project_id": p.id, "column_id": col.id}), follow=True)
        self.assertEqual(resp.status_code, 200)
        # Column must still exist
        self.assertTrue(KanbanColumn.objects.filter(id=col.id).exists())
        self.assertIn("kartlar bulunmaktadır".encode("utf-8"), resp.content)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class JiraImportAndSyncTests(TestCase):
    def setUp(self):
        from unittest.mock import MagicMock
        from .models import JiraConnection, Sprint

        self.admin_role = Role.objects.create(name="Admin", slug="admin", level=Role.LEVEL_ADMIN)
        self.pm_role = Role.objects.create(name="Proje Yöneticisi", slug="pm", level=Role.LEVEL_PROJECT_MANAGER)
        self.prog_role = Role.objects.create(name="Proje Programcısı", slug="prog", level=Role.LEVEL_PROGRAMMER)
        self.viewer_role = Role.objects.create(name="İzleyici", slug="viewer", level=Role.LEVEL_VIEWER)

        self.admin = User.objects.create_superuser(username="admin_user", password="p", email="adm@e.com", role=self.admin_role)
        self.pm = User.objects.create_user(username="pm_jira", password="p", email="pm_j@e.com", role=self.pm_role)
        self.prog = User.objects.create_user(username="prog_jira", password="p", email="prog_j@e.com", role=self.prog_role)
        self.viewer = User.objects.create_user(username="view_jira", password="p", email="view_j@e.com", role=self.viewer_role)

        self.conn = JiraConnection.objects.create(
            name="Test Jira",
            host="https://jira.example.local",
            username="testuser",
            password="secretpassword",
            created_by=self.pm,
        )
        self.project = Project.objects.create(
            key="KONF",
            name="Konfigürasyon Projesi",
            jira_connection=self.conn,
            created_by=self.pm,
        )
        self.prog.project = self.project
        self.prog.save()
        self.col_todo = KanbanColumn.objects.create(project=self.project, name="Yapılacak", position=0)
        self.col_doing = KanbanColumn.objects.create(project=self.project, name="Geliştirmede", position=1)
        self.col_done = KanbanColumn.objects.create(project=self.project, name="Tamamlandı", position=2)

        self.client = Client()

    def test_sync_statuses_creates_jira_status_objects(self):
        from unittest.mock import MagicMock, patch
        from .services import JiraService

        dummy_status1 = MagicMock()
        dummy_status1.name = "In Progress"
        dummy_status1.id = "3"
        dummy_status1.statusCategory = {"key": "indeterminate", "colorName": "yellow"}

        dummy_status2 = MagicMock()
        dummy_status2.name = "Done"
        dummy_status2.id = "6"
        dummy_status2.statusCategory = {"key": "done", "colorName": "green"}

        service = JiraService()
        with patch.object(service, "connect", return_value={"name": "testuser"}):
            service.client = MagicMock()
            service.client.jira.statuses.return_value = [dummy_status1, dummy_status2]
            count = service.sync_statuses()
            self.assertEqual(count, 2)

        self.assertTrue(JiraStatus.objects.filter(jira_status_key="In Progress").exists())
        self.assertTrue(JiraStatus.objects.filter(jira_status_key="Done").exists())
        s1 = JiraStatus.objects.get(jira_status_key="In Progress")
        self.assertEqual(s1.jira_id, 3)
        self.assertEqual(s1.color.get("colorName"), "yellow")

    def test_jira_sync_statuses_view_success(self):
        from unittest.mock import patch

        self.client.force_login(self.pm)
        with patch("kanbanapp.views.JiraService.sync_statuses", return_value=5):
            resp = self.client.get(reverse("jira_sync_statuses", kwargs={"connection_id": self.conn.id}), follow=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("5 adet statü başarıyla çekildi".encode("utf-8"), resp.content)

    def test_jira_sync_statuses_view_permission_denied_for_programmer(self):
        self.client.force_login(self.prog)
        resp = self.client.get(reverse("jira_sync_statuses", kwargs={"connection_id": self.conn.id}))
        self.assertEqual(resp.status_code, 403)

    def test_project_jira_sync_statuses_view_success(self):
        from unittest.mock import patch

        self.client.force_login(self.pm)
        with patch("kanbanapp.views.JiraService.sync_statuses", return_value=8):
            resp = self.client.get(reverse("project_jira_sync_statuses", kwargs={"project_id": self.project.id}), follow=True)
            self.assertEqual(resp.status_code, 200)
            self.assertIn("8 adet statü başarıyla çekildi".encode("utf-8"), resp.content)

    def test_kanban_card_import_jira_view_creates_card_and_maps_status(self):
        from unittest.mock import patch

        # Create JiraStatus and StatusMapping for "In Progress" -> col_doing
        js = JiraStatus.objects.create(jira_status_key="In Progress", name="In Progress", jira_id=3)
        StatusMapping.objects.create(project=self.project, app_status=self.col_doing, jira_status=js)

        mock_issue = {
            "id": "10042",
            "key": "KONF-42",
            "summary": "Veritabanı migration hatası çözülecek",
            "description": "Migration dosyaları sıralanacak",
            "status_key": "In Progress",
            "status_id": 3,
            "assignee": "prog_jira",
            "reporter": "pm_jira",
            "created": "2026-09-29",
            "updated": "2026-09-29",
            "sprint": None,
            "epic_key": None,
            "blocks": [],
            "blocked_by": [],
        }

        self.client.force_login(self.pm)

        # GET should render import form
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=[]):
            get_resp = self.client.get(reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}))
            self.assertEqual(get_resp.status_code, 200)
            self.assertIn("Jira'dan İş Ekle".encode("utf-8"), get_resp.content)

        # POST with issue key
        with patch("kanbanapp.views.JiraService.get_project_issue", return_value=mock_issue):
            post_resp = self.client.post(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {
                    "jira_key": "KONF-42",
                    "difficulty_level": "5",
                },
                follow=True,
            )
            self.assertEqual(post_resp.status_code, 200)
            self.assertContains(post_resp, "panoya eklendi")

        # Verify card
        card = KanbanCard.objects.filter(project=self.project, jira_key="KONF-42").first()
        self.assertIsNotNone(card)
        self.assertEqual(card.title, "Veritabanı migration hatası çözülecek")
        self.assertEqual(card.description, "Migration dosyaları sıralanacak")
        self.assertEqual(card.jira_issue_id, 10042)
        self.assertEqual(card.difficulty_level, 5)
        # Verify it mapped to col_doing
        self.assertEqual(card.column_id, self.col_doing.id)

        # Verify JiraIssue snapshot
        jissue = JiraIssue.objects.filter(project=self.project, jira_key="KONF-42").first()
        self.assertIsNotNone(jissue)
        self.assertEqual(jissue.summary, "Veritabanı migration hatası çözülecek")
        self.assertEqual(jissue.status_key, "In Progress")

    def test_kanban_card_import_jira_updates_existing_card(self):
        from unittest.mock import patch

        card = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Eski Başlık",
            jira_key="KONF-10",
        )

        mock_issue = {
            "id": "10010",
            "key": "KONF-10",
            "summary": "Yeni Güncel Başlık",
            "description": "Yeni Açıklama",
            "status_key": "Yapılacak",
            "status_id": 1,
            "assignee": None,
            "reporter": None,
            "created": "",
            "updated": "",
            "sprint": None,
            "epic_key": None,
            "blocks": [],
            "blocked_by": [],
        }

        self.client.force_login(self.prog)
        with patch("kanbanapp.views.JiraService.get_project_issue", return_value=mock_issue):
            post_resp = self.client.post(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jira_key": "KONF-10"},
                follow=True,
            )
            self.assertEqual(post_resp.status_code, 200)
            self.assertContains(post_resp, "zaten panoda mevcuttu")

        card.refresh_from_db()
        self.assertEqual(card.title, "Yeni Güncel Başlık")
        self.assertEqual(card.description, "Yeni Açıklama")

    def test_kanban_card_jira_refresh_view(self):
        from unittest.mock import patch

        js_done = JiraStatus.objects.create(jira_status_key="Done", name="Done", jira_id=6)
        StatusMapping.objects.create(project=self.project, app_status=self.col_done, jira_status=js_done)

        card = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Önceki Başlık",
            description="Önceki açıklama",
            jira_key="KONF-99",
            jira_issue_id=10099,
        )

        mock_updated = {
            "id": "10099",
            "key": "KONF-99",
            "summary": "Jira'da Güncellenmiş Başlık",
            "description": "Jira'da Güncellenmiş Açıklama",
            "status_key": "Done",
            "status_id": 6,
            "assignee": "prog_jira",
            "reporter": "pm_jira",
            "created": "",
            "updated": "2026-09-29T10:00:00",
            "sprint": None,
            "epic_key": None,
            "blocks": [],
            "blocked_by": [],
        }

        self.client.force_login(self.pm)
        with patch("kanbanapp.views.JiraService.get_project_issue", return_value=mock_updated):
            resp = self.client.get(
                reverse("kanban_card_jira_refresh", kwargs={"project_id": self.project.id, "card_id": card.id}),
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "güncellendi")

        card.refresh_from_db()
        self.assertEqual(card.title, "Jira'da Güncellenmiş Başlık")
        self.assertEqual(card.description, "Jira'da Güncellenmiş Açıklama")
        # Jira'dan gelen statü PANoya yazılmaz: kolon projenin kontrolündedir.
        self.assertEqual(card.column_id, self.col_todo.id)
        self.assertContains(resp, "Pano kolonu değiştirilmedi")

    def test_card_without_jira_key_rejected(self):
        self.client.force_login(self.prog)
        resp = self.client.post(
            reverse("kanban_card_create", kwargs={"project_id": self.project.id}),
            {"column": self.col_todo.id, "title": "Unlinked Task"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Jira")
        self.assertEqual(KanbanCard.objects.filter(title="Unlinked Task").count(), 0)

    def test_refresh_project_updates_existing_card_contents_from_jira(self):
        from unittest.mock import patch

        card = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Eski Başlık",
            description="Eski Açıklama",
            jira_key="KONF-77",
            jira_issue_id=777,
        )

        mock_pull = [
            {
                "id": "777",
                "key": "KONF-77",
                "summary": "Jira'da Değişen Başlık",
                "description": "Jira'da Değişen Açıklama",
                "status_key": "Yapılacak",
                "status_id": 1,
                "assignee": None,
                "reporter": None,
                "created": "",
                "updated": "2026-09-29T11:00:00",
                "sprint": None,
                "epic_key": None,
                "blocks": [],
                "blocked_by": [],
            }
        ]

        self.client.force_login(self.pm)
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_pull), \
             patch("kanbanapp.views.JiraService.sync_statuses", return_value=1):
            resp = self.client.post(reverse("refresh_project", kwargs={"project_id": self.project.id}), follow=True)
            self.assertEqual(resp.status_code, 200)

        card.refresh_from_db()
        self.assertEqual(card.title, "Jira'da Değişen Başlık")
        self.assertEqual(card.description, "Jira'da Değişen Açıklama")


class CardEditJiraFormatTests(TestCase):
    def setUp(self):
        self.pm_role = Role.objects.create(name="Proje Yöneticisi", slug="pm", level=Role.LEVEL_PROJECT_MANAGER)
        self.pm = User.objects.create_user(username="pm_user", password="x", email="pm@test.local", role=self.pm_role)
        self.project = Project.objects.create(name="Proje 1", key="PRJ", created_by=self.pm)
        self.col = KanbanColumn.objects.create(project=self.project, name="To Do", position=0)
        from .models import JiraIssue
        self.jira_issue = JiraIssue.objects.create(
            project=self.project,
            jira_key="PRJ-101",
            jira_id="101",
            summary="Örnek İş",
            description="h2. Başlık\n*bold*\n{code:python}\nprint('hello')\n{code}\n<script>alert(1)</script>",
        )
        self.card = KanbanCard.objects.create(
            project=self.project,
            column=self.col,
            title="Örnek İş",
            description=self.jira_issue.description,
            jira_key="PRJ-101",
            difficulty_level=3,
        )

    def test_render_jira_markup_formatting_and_security(self):
        from kanbanapp.templatetags.jira_filters import render_jira_markup
        html_out = render_jira_markup(self.card.description)
        # Check headings
        self.assertIn('<h2 class="jira-h2">Başlık</h2>', html_out)
        # Check bold
        self.assertIn("<strong>bold</strong>", html_out)
        # Check code block with safe escaped code
        self.assertIn('<pre class="jira-code-block"><code>print(&#x27;hello&#x27;)</code></pre>', html_out)
        # Check XSS prevention: <script> must be escaped
        self.assertNotIn("<script>", html_out)
        self.assertIn("&lt;script&gt;", html_out)

    def test_card_edit_view_renders_wide_layout_and_description(self):
        self.client.force_login(self.pm)
        resp = self.client.get(
            reverse("kanban_card_edit", kwargs={"project_id": self.project.id, "card_id": self.card.id})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "card-edit-wrapper")
        self.assertContains(resp, "jira-description-container")
        self.assertContains(resp, "PRJ-101")
        self.assertContains(resp, "jira-code-block")

    def test_card_edit_description_is_tamper_proof(self):
        self.client.force_login(self.pm)
        resp = self.client.post(
            reverse("kanban_card_edit", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
            {
                "column": self.col.id,
                "difficulty_level": 5,
                "jira_key": "PRJ-101",
                "title": "Hacked Title",
                "description": "Hacked Description",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.card.refresh_from_db()
        # Difficulty should be updated
        self.assertEqual(self.card.difficulty_level, 5)
        # Title and description must remain intact from Jira!
        self.assertEqual(self.card.title, "Örnek İş")
        self.assertEqual(
            self.card.description,
            "h2. Başlık\n*bold*\n{code:python}\nprint('hello')\n{code}\n<script>alert(1)</script>",
        )

class ProjectAccessAndMemberTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(username="admin_perm", password="p")
        self.pm_role, _ = Role.objects.get_or_create(
            slug="pm_perm_slug", defaults={"name": "Proje Yöneticisi Perm", "level": Role.LEVEL_PROJECT_MANAGER}
        )
        self.prog_role, _ = Role.objects.get_or_create(
            slug="prog_perm_slug", defaults={"name": "Proje Programcısı Perm", "level": Role.LEVEL_PROGRAMMER}
        )

    def test_assigned_project_manager_can_view_and_manage_project(self):
        pm_user = User.objects.create_user(username="pm_assigned", password="p", email="pm_a@test.com", role=self.pm_role)
        p = Project.objects.create(key="PRM", name="Permission Project", created_by=self.admin)
        from .models import ProjectMember
        ProjectMember.objects.create(project=p, user=pm_user)

        self.client.force_login(pm_user)
        # Dashboard lists the project
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "Permission Project")

        # Projects list shows the project
        proj_resp = self.client.get(reverse("projects"))
        self.assertEqual(proj_resp.status_code, 200)
        self.assertContains(proj_resp, "Permission Project")

        # Board access is allowed
        board_resp = self.client.get(reverse("board", kwargs={"project_id": p.id}))
        self.assertEqual(board_resp.status_code, 200)
        self.assertTrue(board_resp.context["can_manage_project"])

    def test_project_member_programmer_can_view_project(self):
        prog_user = User.objects.create_user(username="prog_member", password="p", email="pr_m@test.com", role=self.prog_role)
        p = Project.objects.create(key="MBR", name="Member Project", created_by=self.admin)
        from .models import ProjectMember
        ProjectMember.objects.create(project=p, user=prog_user)

        self.client.force_login(prog_user)
        # Dashboard lists the project
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertContains(dash_resp, "Member Project")

        # Board access is allowed
        board_resp = self.client.get(reverse("board", kwargs={"project_id": p.id}))
        self.assertEqual(board_resp.status_code, 200)

    def test_user_project_and_project_member_sync(self):
        p = Project.objects.create(key="SNC", name="Sync Project", created_by=self.admin)
        from .models import ProjectMember
        u = User.objects.create_user(username="sync_user", password="p", email="sync@test.com", project=p)
        # ProjectMember is auto-created on User save
        self.assertTrue(ProjectMember.objects.filter(project=p, user=u).exists())

        u2 = User.objects.create_user(username="sync_user2", password="p", email="sync2@test.com")
        self.assertIsNone(u2.project)
        pm = ProjectMember.objects.create(project=p, user=u2)
        u2.refresh_from_db()
        self.assertEqual(u2.project_id, p.id)


class JiraStatusSyncOptionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(username="admin_sync_opt", password="p")
        self.conn = JiraConnection.objects.create(name="Sync Jira", host="https://jira.sync.local", username="u", password="p", created_by=self.admin)
        self.project = Project.objects.create(key="JSO", name="Sync Option Project", created_by=self.admin, jira_connection=self.conn, sync_jira_status=True)
        self.col_todo = KanbanColumn.objects.create(project=self.project, name="To Do", position=0)
        self.col_done = KanbanColumn.objects.create(project=self.project, name="Done", position=1)
        self.js_done = JiraStatus.objects.create(name="Done", jira_status_key="DONE")
        self.mapping_done = StatusMapping.objects.create(project=self.project, app_status=self.col_done, jira_status=self.js_done, transfer_to_jira=True)
        self.card = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Sync Task", jira_key="JSO-1")
        self.client.force_login(self.admin)

    @override_settings(JIRA_WRITE_ENABLED=True)
    def test_move_card_with_sync_enabled_calls_transition(self):
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.transition_issue") as mock_trans:
            resp = self.client.post(
                reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
                {"column_id": self.col_done.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            mock_trans.assert_called_once()
            self.card.refresh_from_db()
            self.assertEqual(self.card.column_id, self.col_done.id)

    def test_move_card_with_project_sync_disabled_skips_transition(self):
        self.project.sync_jira_status = False
        self.project.save()
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.transition_issue") as mock_trans:
            resp = self.client.post(
                reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
                {"column_id": self.col_done.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            mock_trans.assert_not_called()
            self.assertIn("salt okunur", resp.content.decode("utf-8"))
            self.card.refresh_from_db()
            self.assertEqual(self.card.column_id, self.col_done.id)

    def test_move_card_with_mapping_transfer_disabled_skips_transition(self):
        self.mapping_done.transfer_to_jira = False
        self.mapping_done.save()
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.transition_issue") as mock_trans:
            resp = self.client.post(
                reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
                {"column_id": self.col_done.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            mock_trans.assert_not_called()
            self.assertIn("salt okunur", resp.content.decode("utf-8"))
            self.card.refresh_from_db()
            self.assertEqual(self.card.column_id, self.col_done.id)

    @override_settings(JIRA_WRITE_ENABLED=True)
    def test_move_card_with_mapping_transfer_disabled_skips_transition_when_write_enabled(self):
        self.mapping_done.transfer_to_jira = False
        self.mapping_done.save()
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.transition_issue") as mock_trans:
            resp = self.client.post(
                reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
                {"column_id": self.col_done.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            mock_trans.assert_not_called()
            self.assertIn("Jira statü aktarımı yapılmadı", resp.content.decode("utf-8"))
            self.card.refresh_from_db()
            self.assertEqual(self.card.column_id, self.col_done.id)

    @override_settings(JIRA_WRITE_ENABLED=False)
    def test_move_card_with_write_disabled_never_calls_transition(self):
        """Salt okunur modda (varsayılan) transition asla çağrılmaz."""
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.transition_issue") as mock_trans:
            resp = self.client.post(
                reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
                {"column_id": self.col_done.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            mock_trans.assert_not_called()
            self.assertIn("salt okunur", resp.content.decode("utf-8"))
            self.card.refresh_from_db()
            self.assertEqual(self.card.column_id, self.col_done.id)

    def test_refresh_project_does_not_override_columns_when_sync_disabled(self):
        self.project.sync_jira_status = False
        self.project.save()
        mock_issues = [{
            "id": "1001",
            "key": "JSO-1",
            "summary": "Updated Title",
            "description": "Updated Desc",
            "status_id": "99",
            "status_key": "Done",
            "assignee": None,
            "reporter": None,
            "created": "",
            "updated": "",
            "sprint": None,
            "epic_key": None,
        }]
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_issues), \
             patch("kanbanapp.views.JiraService.sync_statuses", return_value=1):
            resp = self.client.post(reverse("refresh_project", kwargs={"project_id": self.project.id}), follow=True)
            self.assertEqual(resp.status_code, 200)

        self.card.refresh_from_db()
        # Title updated
        self.assertEqual(self.card.title, "Updated Title")
        # Column MUST stay as col_todo because sync_jira_status is False!
        self.assertEqual(self.card.column_id, self.col_todo.id)


class MultiStatusMappingAndScreenTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="pm_tester", password="password123")
        self.client = Client()
        self.client.force_login(self.user)
        self.conn = JiraConnection.objects.create(
            name="Test Jira", host="https://jira.example.local", username="admin", password="enc_password",
            created_by=self.user,
        )
        self.project = Project.objects.create(
            key="MULT", name="Multi Status Project", created_by=self.user,
            jira_connection=self.conn, sync_jira_status=True,
        )
        self.col_todo = KanbanColumn.objects.create(project=self.project, name="Yapılacak", position=0)
        self.col_dev = KanbanColumn.objects.create(project=self.project, name="Geliştirme", position=1)
        self.col_review = KanbanColumn.objects.create(project=self.project, name="Kod İnceleme", position=2)

        self.js_todo = JiraStatus.objects.create(jira_status_key="to_do", name="To Do")
        self.js_in_prog = JiraStatus.objects.create(jira_status_key="in_progress", name="In Progress")
        self.js_review = JiraStatus.objects.create(jira_status_key="review", name="In Review")

        self.card = KanbanCard.objects.create(
            project=self.project, column=self.col_todo, title="Multi Card", jira_key="MULT-1"
        )

    @override_settings(JIRA_WRITE_ENABLED=True)
    def test_multiple_jira_statuses_for_single_app_status_picks_primary_on_move(self):
        # Column 'Geliştirme' has 2 Jira statuses mapped: 'In Progress' (primary) and 'In Review'
        m1 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_in_prog,
            is_primary=True, transfer_to_jira=True
        )
        m2 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_review,
            is_primary=False, transfer_to_jira=True
        )

        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.transition_issue") as mock_trans:
            resp = self.client.post(
                reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
                {"column_id": self.col_dev.id},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            mock_trans.assert_called_once_with(self.project, "MULT-1", "In Progress")

    def test_fine_grained_app_statuses_preserves_card_column_on_jira_refresh(self):
        # Two app columns mapped to the same Jira status ('In Progress')
        m_dev = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_in_prog,
            is_primary=True, transfer_to_jira=True
        )
        m_rev = StatusMapping.objects.create(
            project=self.project, app_status=self.col_review, jira_status=self.js_in_prog,
            is_primary=False, transfer_to_jira=True
        )
        self.card.column = self.col_review
        self.card.save()

        mock_issues = [{
            "id": "2001",
            "key": "MULT-1",
            "summary": "Multi Card Updated",
            "description": "Desc",
            "status_id": "10",
            "status_key": "In Progress",
            "assignee": None,
            "reporter": None,
            "created": "",
            "updated": "",
            "sprint": None,
            "epic_key": None,
        }]
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_issues), \
             patch("kanbanapp.views.JiraService.sync_statuses", return_value=1):
            resp = self.client.post(reverse("refresh_project", kwargs={"project_id": self.project.id}), follow=True)
            self.assertEqual(resp.status_code, 200)

        self.card.refresh_from_db()
        self.assertEqual(self.card.column_id, self.col_review.id)

    def test_project_status_mappings_screen_get(self):
        resp = self.client.get(reverse("project_status_mappings", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Jira Statü Eşleme")
        self.assertContains(resp, "Yapılacak")
        self.assertContains(resp, "Geliştirme")
        self.assertContains(resp, "Kod İnceleme")

    def test_project_status_mappings_add_mapping(self):
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {
                "action": "add_mapping",
                "column_id": self.col_todo.id,
                "jira_status_id": self.js_todo.id,
                "transfer_to_jira": "1",
                "is_primary": "1",
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        mapping = StatusMapping.objects.filter(project=self.project, app_status=self.col_todo, jira_status=self.js_todo).first()
        self.assertIsNotNone(mapping)
        self.assertTrue(mapping.is_primary)
        self.assertTrue(mapping.transfer_to_jira)

    def test_project_status_mappings_set_primary(self):
        m1 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_in_prog,
            is_primary=True, transfer_to_jira=True
        )
        m2 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_review,
            is_primary=False, transfer_to_jira=True
        )

        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "set_primary", "mapping_id": m2.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        m1.refresh_from_db()
        m2.refresh_from_db()
        self.assertFalse(m1.is_primary)
        self.assertTrue(m2.is_primary)

    def test_project_status_mappings_toggle_transfer(self):
        m = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_in_prog,
            is_primary=True, transfer_to_jira=True
        )
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "toggle_transfer", "mapping_id": m.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        m.refresh_from_db()
        self.assertFalse(m.transfer_to_jira)

    def test_project_status_mappings_delete_mapping_primary_fallback(self):
        m1 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_in_prog,
            is_primary=True, transfer_to_jira=True
        )
        m2 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_dev, jira_status=self.js_review,
            is_primary=False, transfer_to_jira=True
        )

        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "delete_mapping", "mapping_id": m1.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(StatusMapping.objects.filter(id=m1.id).exists())
        m2.refresh_from_db()
        self.assertTrue(m2.is_primary)

    def test_project_status_mappings_auto_map(self):
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "auto_map"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        mapped = StatusMapping.objects.filter(project=self.project, app_status=self.col_todo, jira_status=self.js_todo).exists()
        self.assertTrue(mapped)

    def test_project_status_mappings_toggle_project_sync(self):
        self.assertTrue(self.project.sync_jira_status)
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "toggle_project_sync"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.project.refresh_from_db()
        self.assertFalse(self.project.sync_jira_status)

    def test_project_status_mappings_move_mapping(self):
        m1 = StatusMapping.objects.create(
            project=self.project, app_status=self.col_todo, jira_status=self.js_todo,
            is_primary=True, transfer_to_jira=True
        )
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "move_mapping", "mapping_id": m1.id, "target_column_id": self.col_dev.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        m1.refresh_from_db()
        self.assertEqual(m1.app_status_id, self.col_dev.id)

    def test_toggle_jira_status_visibility_global(self):
        # 1. Hide unmapped js_review system-wide
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "toggle_jira_status_visibility", "jira_status_id": self.js_review.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.js_review.refresh_from_db()
        self.assertTrue(self.js_review.is_hidden)
        self.assertContains(resp, "sistem genelinde gizlendi")

        # 2. Toggle again to unhide
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "toggle_jira_status_visibility", "jira_status_id": self.js_review.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.js_review.refresh_from_db()
        self.assertFalse(self.js_review.is_hidden)
        self.assertContains(resp, "yeniden görünür yapıldı")

    def test_toggle_jira_status_visibility_prevents_hiding_mapped_status(self):
        StatusMapping.objects.create(
            project=self.project, app_status=self.col_todo, jira_status=self.js_todo,
            is_primary=True, transfer_to_jira=True
        )
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "toggle_jira_status_visibility", "jira_status_id": self.js_todo.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Gizlemeden önce eşlemeyi kaldırmalısınız")
        self.js_todo.refresh_from_db()
        self.assertFalse(self.js_todo.is_hidden)

    def test_bulk_update_hidden_statuses(self):
        js_unused1 = JiraStatus.objects.create(jira_status_key="unused1", name="Unused Status 1")
        js_unused2 = JiraStatus.objects.create(jira_status_key="unused2", name="Unused Status 2")

        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {
                "action": "bulk_update_hidden_statuses",
                "hidden_status_ids": [str(js_unused1.id), str(js_unused2.id)],
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Jira statü görünürlük ayarları sistem genelinde kaydedildi")
        js_unused1.refresh_from_db()
        js_unused2.refresh_from_db()
        self.assertTrue(js_unused1.is_hidden)
        self.assertTrue(js_unused2.is_hidden)

    def test_hidden_status_excluded_from_auto_map_and_dropdowns(self):
        from kanbanapp.forms import StatusMappingForm

        # Hide js_todo system-wide
        self.js_todo.is_hidden = True
        self.js_todo.save(update_fields=["is_hidden"])

        # 1. auto_map must NOT map js_todo
        resp = self.client.post(
            reverse("project_status_mappings", kwargs={"project_id": self.project.id}),
            {"action": "auto_map"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        mapped = StatusMapping.objects.filter(project=self.project, app_status=self.col_todo, jira_status=self.js_todo).exists()
        self.assertFalse(mapped)

        # 2. GET view context must exclude js_todo from available_jira_statuses
        resp = self.client.get(reverse("project_status_mappings", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        col_data = resp.context["columns_data"][0]
        avail_ids = [js.id for js in col_data["available_jira_statuses"]]
        self.assertNotIn(self.js_todo.id, avail_ids)
        self.assertGreaterEqual(resp.context["hidden_jira_count"], 1)

        # 3. StatusMappingForm must exclude js_todo
        form = StatusMappingForm(project=self.project)
        self.assertNotIn(self.js_todo, form.fields["jira_status"].queryset)

    def test_kanban_cards_reorder_view_success(self):
        col = KanbanColumn.objects.create(project=self.project, name="Col1", status_type="custom", position=0)
        c1 = KanbanCard.objects.create(project=self.project, column=col, title="Card 1", position=0)
        c2 = KanbanCard.objects.create(project=self.project, column=col, title="Card 2", position=1)
        c3 = KanbanCard.objects.create(project=self.project, column=col, title="Card 3", position=2)

        import json
        resp = self.client.post(
            reverse("kanban_cards_reorder", kwargs={"project_id": self.project.id}),
            data=json.dumps({"column_id": col.id, "card_ids": [c3.id, c1.id, c2.id]}),
            content_type="application/json",
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")

        c1.refresh_from_db()
        c2.refresh_from_db()
        c3.refresh_from_db()
        self.assertEqual(c3.position, 0)
        self.assertEqual(c1.position, 1)
        self.assertEqual(c2.position, 2)

    def test_kanban_card_move_view_with_position(self):
        col1 = KanbanColumn.objects.create(project=self.project, name="Col A", status_type="custom", position=0)
        col2 = KanbanColumn.objects.create(project=self.project, name="Col B", status_type="custom", position=1)
        card = KanbanCard.objects.create(project=self.project, column=col1, title="Move Card", position=0)

        resp = self.client.post(
            reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": card.id}),
            {"column_id": col2.id, "position": "3", "skip_jira_sync": "1"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        card.refresh_from_db()
        self.assertEqual(card.column_id, col2.id)
        self.assertEqual(card.position, 3)

    def test_kanban_columns_reorder_view(self):
        col1 = KanbanColumn.objects.create(project=self.project, name="Col 1", position=0)
        col2 = KanbanColumn.objects.create(project=self.project, name="Col 2", position=1)
        col3 = KanbanColumn.objects.create(project=self.project, name="Col 3", position=2)

        import json
        resp = self.client.post(
            reverse("kanban_columns_reorder", kwargs={"project_id": self.project.id}),
            data=json.dumps({"column_ids": [col3.id, col1.id, col2.id]}),
            content_type="application/json",
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "ok")

        col1.refresh_from_db()
        col2.refresh_from_db()
        col3.refresh_from_db()
        self.assertEqual(col3.position, 0)
        self.assertEqual(col1.position, 1)
        self.assertEqual(col2.position, 2)

    def test_kanban_columns_reorder_missing_params(self):
        resp = self.client.post(
            reverse("kanban_columns_reorder", kwargs={"project_id": self.project.id}),
            data={},
            content_type="application/json",
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        self.assertEqual(resp.status_code, 400)

    def test_kanban_columns_reorder_permission_denied_for_non_member(self):
        role_prog, _ = Role.objects.get_or_create(slug="proje-programcisi", defaults={"name": "Proje Programcısı", "level": Role.PROGRAMMER})
        other_user = User.objects.create_user(username="stranger", email="stranger_col@example.com", password="pass12345", role=role_prog)
        other_client = Client()
        other_client.force_login(other_user)

        import json
        resp = other_client.post(
            reverse("kanban_columns_reorder", kwargs={"project_id": self.project.id}),
            data=json.dumps({"column_ids": [self.col_todo.id]}),
            content_type="application/json",
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        self.assertEqual(resp.status_code, 403)


class JqlCardImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="jql_admin", password="password123")
        self.client = Client()
        self.client.force_login(self.user)
        self.conn = JiraConnection.objects.create(
            name="JQL Jira", host="https://jira.example.local", username="admin", password="enc_password",
            created_by=self.user,
        )
        self.project = Project.objects.create(
            key="JQLP", name="JQL Project", created_by=self.user,
            jira_connection=self.conn, sync_jira_status=True,
        )
        self.col_todo = KanbanColumn.objects.create(project=self.project, name="Yapılacak", position=0)
        self.col_done = KanbanColumn.objects.create(project=self.project, name="Tamamlandı", position=1)

    def test_jql_search_returns_open_issues(self):
        mock_issues = [
            {"id": "501", "key": "JQLP-1", "summary": "Open Bug 1", "status_key": "Open", "assignee": "alice", "description": ""},
            {"id": "502", "key": "JQLP-2", "summary": "In Progress Feature", "status_key": "In Progress", "assignee": "bob", "description": ""},
        ]
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_issues):
            resp = self.client.get(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jql": 'project = "JQLP"'},
            )
            self.assertEqual(resp.status_code, 200)
            issues_in_context = resp.context["issues"]
            self.assertEqual(len(issues_in_context), 2)
            self.assertEqual(issues_in_context[0]["key"], "JQLP-1")
            self.assertEqual(issues_in_context[1]["key"], "JQLP-2")
            self.assertContains(resp, "Open Bug 1")
            self.assertContains(resp, "In Progress Feature")

    def test_closed_and_resolved_issues_are_strictly_filtered_out(self):
        mock_issues = [
            {"id": "601", "key": "JQLP-10", "summary": "Open Issue", "status_key": "To Do", "description": ""},
            {"id": "602", "key": "JQLP-11", "summary": "Resolved Issue", "status_key": "Resolved", "description": ""},
            {"id": "603", "key": "JQLP-12", "summary": "Closed Issue", "status_key": "Closed", "description": ""},
            {"id": "604", "key": "JQLP-13", "summary": "Done Status Issue", "status_key": "Done", "description": ""},
            {"id": "605", "key": "JQLP-14", "summary": "Status Category Done", "status_key": "Custom Status", "status_category": "done", "description": ""},
            {"id": "606", "key": "JQLP-15", "summary": "Resolution Set", "status_key": "Open", "resolution": "Fixed", "description": ""},
            {"id": "607", "key": "JQLP-16", "summary": "Kapatıldı", "status_key": "Kapatıldı", "description": ""},
            {"id": "608", "key": "JQLP-17", "summary": "Çözüldü", "status_key": "Çözüldü", "description": ""},
            {"id": "609", "key": "JQLP-18", "summary": "Ready Issue", "status_key": "Ready", "description": ""},
            {"id": "610", "key": "JQLP-19", "summary": "Ready for Deploy", "status_key": "Ready for Deploy", "description": ""},
            {"id": "611", "key": "JQLP-20", "summary": "Hazır Issue", "status_key": "Hazır", "description": ""},
        ]
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_issues):
            resp = self.client.get(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jql": 'project = "JQLP"'},
            )
            self.assertEqual(resp.status_code, 200)
            issues_in_context = resp.context["issues"]
            # Only JQLP-10 is open! All other 10 closed/resolved/ready issues MUST be excluded!
            self.assertEqual(len(issues_in_context), 1)
            self.assertEqual(issues_in_context[0]["key"], "JQLP-10")
            self.assertContains(resp, "Open Issue")
            self.assertNotContains(resp, "Resolved Issue")
            self.assertNotContains(resp, "Closed Issue")
            self.assertNotContains(resp, "Resolution Set")
            self.assertNotContains(resp, "Ready Issue")
            self.assertNotContains(resp, "Ready for Deploy")
            self.assertNotContains(resp, "Hazır Issue")

    def test_direct_import_of_closed_issue_is_rejected(self):
        closed_issue = {
            "id": "701",
            "key": "JQLP-99",
            "summary": "Should Not Import",
            "status_key": "Closed",
            "description": "",
        }
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.get_project_issue", return_value=closed_issue):
            resp = self.client.post(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jira_key": "JQLP-99"},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "kapalı veya çözülmüş durumda")
            # Card must NOT be created
            self.assertFalse(KanbanCard.objects.filter(project=self.project, jira_key="JQLP-99").exists())

    def test_direct_import_of_ready_issue_is_rejected(self):
        ready_issue = {
            "id": "702",
            "key": "JQLP-98",
            "summary": "Ready For Release",
            "status_key": "Ready for Release",
            "description": "",
        }
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.get_project_issue", return_value=ready_issue):
            resp = self.client.post(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jira_key": "JQLP-98"},
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "kapalı veya çözülmüş durumda")
            self.assertFalse(KanbanCard.objects.filter(project=self.project, jira_key="JQLP-98").exists())

    def test_build_open_issues_jql_does_not_contain_invalid_status_names(self):
        from kanbanapp.views import build_open_issues_jql, build_fallback_open_issues_jql
        query = build_open_issues_jql('assignee in ("engin.talay")', "EVDBS")
        # Ensure hardcoded status values that cause 400 are NOT in the JQL
        self.assertNotIn("status not in", query)
        self.assertNotIn("Kapatıldı", query)
        self.assertNotIn("Çözüldü", query)
        self.assertNotIn("Tamamlandı", query)
        self.assertIn("resolution is EMPTY", query)
        self.assertIn("statusCategory != Done", query)

        fallback = build_fallback_open_issues_jql('assignee in ("engin.talay")', "EVDBS")
        self.assertNotIn("status not in", fallback)
        self.assertIn("resolution is EMPTY", fallback)

    def test_import_jira_fallback_ladder(self):
        from unittest.mock import patch
        calls = []

        def mock_pull(project, jql, max_results=100):
            calls.append(jql)
            if "statusCategory" in jql:
                raise Exception("JiraError HTTP 400: statusCategory is not valid")
            if "resolution is EMPTY" in jql:
                raise Exception("JiraError HTTP 400: resolution error")
            return [{"id": "999", "key": "JQLP-RAW", "summary": "Raw Issue", "status_key": "Open"}]

        with patch("kanbanapp.views.JiraService.pull_project_issues", side_effect=mock_pull):
            resp = self.client.get(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jql": 'assignee = "test"'},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(len(calls), 3)
            self.assertIn("statusCategory", calls[0])
            self.assertIn("resolution is EMPTY", calls[1])
            self.assertEqual(calls[2], 'assignee = "test"')
            self.assertContains(resp, "Raw Issue")

    def test_already_imported_cards_are_cleaned_out_of_search_results(self):
        # Already created on the board
        KanbanCard.objects.create(
            project=self.project, column=self.col_todo, title="Existing Card", jira_key="JQLP-EXIST"
        )
        mock_issues = [
            {"id": "801", "key": "JQLP-EXIST", "summary": "Already Added Issue", "status_key": "Open", "description": ""},
            {"id": "802", "key": "JQLP-NEW", "summary": "Brand New Issue", "status_key": "Open", "description": ""},
        ]
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_issues):
            resp = self.client.get(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {"jql": 'project = "JQLP"'},
            )
            self.assertEqual(resp.status_code, 200)
            issues_in_context = resp.context["issues"]
            # JQLP-EXIST must be cleaned out! Only JQLP-NEW is listed!
            self.assertEqual(len(issues_in_context), 1)
            self.assertEqual(issues_in_context[0]["key"], "JQLP-NEW")
            self.assertContains(resp, "Brand New Issue")
            self.assertNotContains(resp, "Already Added Issue")

    def test_batch_manual_card_addition(self):
        mock_issues_db = {
            "JQLP-B1": {"id": "901", "key": "JQLP-B1", "summary": "Batch 1", "status_key": "To Do", "description": "Desc 1"},
            "JQLP-B2": {"id": "902", "key": "JQLP-B2", "summary": "Batch 2", "status_key": "To Do", "description": "Desc 2"},
        }
        from unittest.mock import patch
        with patch("kanbanapp.views.JiraService.get_project_issue", side_effect=lambda proj, key: mock_issues_db[key]):
            resp = self.client.post(
                reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}),
                {
                    "selected_keys": ["JQLP-B1", "JQLP-B2"],
                    "difficulty_level": "3",
                    "column_id": self.col_todo.id,
                },
                follow=True,
            )
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "2 adet Jira işi başarıyla panoya eklendi")
            self.assertTrue(KanbanCard.objects.filter(project=self.project, jira_key="JQLP-B1").exists())
            self.assertTrue(KanbanCard.objects.filter(project=self.project, jira_key="JQLP-B2").exists())
            c1 = KanbanCard.objects.get(project=self.project, jira_key="JQLP-B1")
            self.assertEqual(c1.difficulty_level, 3)
            self.assertEqual(c1.column_id, self.col_todo.id)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class ProjectTicketAndMessagingTests(TestCase):
    def setUp(self):
        self.admin_role = Role.objects.create(name="Admin", slug="admin", level=Role.LEVEL_ADMIN)
        self.pm_role = Role.objects.create(name="Proje Yöneticisi", slug="pm", level=Role.LEVEL_PROJECT_MANAGER)
        self.prog_role = Role.objects.create(name="Proje Programcısı", slug="prog", level=Role.LEVEL_PROGRAMMER)

        self.admin = User.objects.create_superuser(username="tadmin", password="p", email="tadmin@e.com", role=self.admin_role)
        self.reporter_user = User.objects.create_user(username="reporter1", password="p", email="rep@e.com", role=self.prog_role)
        self.dev_user = User.objects.create_user(username="dev1", password="p", email="dev@e.com", role=self.prog_role)

        self.project = Project.objects.create(key="TCK", name="Ticket Test Project", created_by=self.admin)
        from .models import ProjectMember
        ProjectMember.objects.create(project=self.project, user=self.reporter_user)
        ProjectMember.objects.create(project=self.project, user=self.dev_user)
        self.col_todo = KanbanColumn.objects.create(project=self.project, name="Yapılacak", status_type="custom", position=0)

        self.client = Client()

    def test_create_bug_and_feature_ticket(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.reporter_user)
        dummy_file = SimpleUploadedFile("screenshot.png", b"fake-png-content", content_type="image/png")

        resp = self.client.post(
            reverse("project_ticket_create", kwargs={"project_id": self.project.id}),
            {
                "project": self.project.id,
                "ticket_type": ProjectTicket.TYPE_BUG,
                "title": "Giriş sayfası 500 hatası veriyor",
                "description": "Kullanıcı hatalı şifre girince uygulama çöküyor.",
                "priority": ProjectTicket.PRIORITY_HIGH,
                "assignee": self.dev_user.id,
                "attachments": [dummy_file],
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(ProjectTicket.objects.filter(project=self.project, title="Giriş sayfası 500 hatası veriyor").exists())

        ticket = ProjectTicket.objects.get(project=self.project, title="Giriş sayfası 500 hatası veriyor")
        self.assertEqual(ticket.reporter, self.reporter_user)
        self.assertEqual(ticket.assignee, self.dev_user)
        self.assertTrue(ticket.is_bug)
        self.assertEqual(ticket.ticket_code, f"TCK-T{ticket.id}")

        # Ek kontrolü
        self.assertEqual(ticket.attachments.count(), 1)
        att = ticket.attachments.first()
        self.assertTrue(att.is_image)
        self.assertEqual(att.uploaded_by, self.reporter_user)

        # İlk sistem yorumu kontrolü
        self.assertTrue(ticket.comments.filter(is_system_note=True).exists())

    def test_ticket_list_view_and_filtering(self):
        t1 = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_BUG,
            title="Kritik UI Hatası",
            reporter=self.reporter_user,
            priority=ProjectTicket.PRIORITY_URGENT,
            status=ProjectTicket.STATUS_OPEN,
        )
        t2 = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_FEATURE,
            title="Excel Dışa Aktarım İsteği",
            reporter=self.reporter_user,
            assignee=self.dev_user,
            priority=ProjectTicket.PRIORITY_MEDIUM,
            status=ProjectTicket.STATUS_RESOLVED,
        )

        self.client.force_login(self.reporter_user)

        # Genel liste
        resp = self.client.get(reverse("ticket_list"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Kritik UI Hatası")
        self.assertContains(resp, "Excel Dışa Aktarım İsteği")

        # Tür filtresi: sadece bug
        resp_bug = self.client.get(reverse("ticket_list"), {"type": "bug"})
        self.assertContains(resp_bug, "Kritik UI Hatası")
        self.assertNotContains(resp_bug, "Excel Dışa Aktarım İsteği")

        # Durum filtresi: all_open
        resp_open = self.client.get(reverse("ticket_list"), {"status": "all_open"})
        self.assertContains(resp_open, "Kritik UI Hatası")
        self.assertNotContains(resp_open, "Excel Dışa Aktarım İsteği")

        # Bana atananlar
        self.client.force_login(self.dev_user)
        resp_me = self.client.get(reverse("ticket_list"), {"assigned": "me"})
        self.assertContains(resp_me, "Excel Dışa Aktarım İsteği")
        self.assertNotContains(resp_me, "Kritik UI Hatası")

    def test_messaging_between_reporter_and_assignee(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        ticket = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_BUG,
            title="Raporlama Donuyor",
            reporter=self.reporter_user,
            assignee=self.dev_user,
            status=ProjectTicket.STATUS_OPEN,
        )

        # İşi açan mesaj atar
        self.client.force_login(self.reporter_user)
        resp_rep = self.client.post(
            reverse("ticket_add_comment", kwargs={"ticket_id": ticket.id}),
            {"message": "Hata sadece Chrome tarayıcısında oluyor bilginize."},
            follow=True,
        )
        self.assertEqual(resp_rep.status_code, 200)

        # Geliştirici (işi yapan) cevap yazar ve ek dosya ekler
        self.client.force_login(self.dev_user)
        dummy_log = SimpleUploadedFile("log.txt", b"error stack trace", content_type="text/plain")
        resp_dev = self.client.post(
            reverse("ticket_add_comment", kwargs={"ticket_id": ticket.id}),
            {
                "message": "Logları inceledim, düzeltiyorum.",
                "attachment": dummy_log,
            },
            follow=True,
        )
        self.assertEqual(resp_dev.status_code, 200)

        comments = ticket.comments.filter(is_system_note=False).order_by("created_at")
        self.assertEqual(comments.count(), 2)

        c1 = comments[0]
        self.assertEqual(c1.author, self.reporter_user)
        self.assertTrue(c1.is_reporter)
        self.assertEqual(c1.author_badge_label, "İşi Açan")

        c2 = comments[1]
        self.assertEqual(c2.author, self.dev_user)
        self.assertTrue(c2.is_assignee)
        self.assertEqual(c2.author_badge_label, "İşi Yapan / Geliştirici")
        self.assertTrue(bool(c2.attachment))

        # Detay sayfasında görüntüleme kontrolü
        detail_resp = self.client.get(reverse("ticket_detail", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Hata sadece Chrome tarayıcısında oluyor")
        self.assertContains(detail_resp, "Logları inceledim, düzeltiyorum.")
        self.assertContains(detail_resp, "İşi Açan")
        self.assertContains(detail_resp, "İşi Yapan / Geliştirici")

    def test_ticket_status_update_and_resolution_notes(self):
        ticket = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_BUG,
            title="CSS Bozulması",
            reporter=self.reporter_user,
            status=ProjectTicket.STATUS_OPEN,
        )

        self.client.force_login(self.dev_user)
        resp = self.client.post(
            reverse("ticket_update_status", kwargs={"ticket_id": ticket.id}),
            {"status": ProjectTicket.STATUS_RESOLVED, "resolution_notes": "Stil dosyası güncellendi."},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

        ticket.refresh_from_db()
        self.assertEqual(ticket.status, ProjectTicket.STATUS_RESOLVED)
        self.assertEqual(ticket.resolution_notes, "Stil dosyası güncellendi.")

        # Sistem yorumu kaydedildi mi?
        self.assertTrue(ticket.comments.filter(message__contains="Çözüldü").exists())

    def test_ticket_assign_and_self_assign(self):
        ticket = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_FEATURE,
            title="Dark Mode Desteği",
            reporter=self.reporter_user,
            status=ProjectTicket.STATUS_OPEN,
        )

        # Geliştirici kendini atar
        self.client.force_login(self.dev_user)
        resp = self.client.post(
            reverse("ticket_assign", kwargs={"ticket_id": ticket.id}),
            {"assignee": self.dev_user.id},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

        ticket.refresh_from_db()
        self.assertEqual(ticket.assignee, self.dev_user)
        self.assertTrue(ticket.comments.filter(message__contains=self.dev_user.username).exists())

        # Atamayı kaldır
        resp_clear = self.client.post(
            reverse("ticket_assign", kwargs={"ticket_id": ticket.id}),
            {"assignee": ""},
            follow=True,
        )
        self.assertEqual(resp_clear.status_code, 200)
        ticket.refresh_from_db()
        self.assertIsNone(ticket.assignee)

    def test_ticket_convert_to_kanban_card(self):
        ticket = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_FEATURE,
            title="Otomatik Mail Bildirimi",
            description="İş bittiğinde mail atılsın.",
            reporter=self.reporter_user,
            assignee=self.dev_user,
            status=ProjectTicket.STATUS_OPEN,
        )

        self.client.force_login(self.dev_user)
        resp = self.client.post(
            reverse("ticket_create_card", kwargs={"ticket_id": ticket.id}),
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

        ticket.refresh_from_db()
        self.assertIsNotNone(ticket.card)
        self.assertEqual(ticket.status, ProjectTicket.STATUS_IN_PROGRESS)
        self.assertIn("Otomatik Mail Bildirimi", ticket.card.title)
        self.assertEqual(ticket.card.assignee, self.dev_user)
        self.assertEqual(ticket.card.column, self.col_todo)

        # Detay sayfasında Kanban kartı bilgisi görüntülenmeli
        detail_resp = self.client.get(reverse("ticket_detail", kwargs={"ticket_id": ticket.id}))
        self.assertContains(detail_resp, "Pano Üzerinde Görüntüle")
        self.assertContains(detail_resp, self.col_todo.name)

    def test_ticket_attachment_upload_and_delete(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        ticket = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_BUG,
            title="Ek Yükleme Testi",
            reporter=self.reporter_user,
        )

        self.client.force_login(self.reporter_user)
        dummy_file = SimpleUploadedFile("extra_doc.pdf", b"pdf-content", content_type="application/pdf")

        # Yeni ek yükle
        resp_upload = self.client.post(
            reverse("ticket_add_attachment", kwargs={"ticket_id": ticket.id}),
            {"file": dummy_file},
            follow=True,
        )
        self.assertEqual(resp_upload.status_code, 200)
        self.assertEqual(ticket.attachments.count(), 1)
        att = ticket.attachments.first()

        # Eki sil
        resp_del = self.client.post(
            reverse("ticket_delete_attachment", kwargs={"ticket_id": ticket.id, "attachment_id": att.id}),
            follow=True,
        )
        self.assertEqual(resp_del.status_code, 200)
        self.assertEqual(ticket.attachments.count(), 0)

    def test_ticket_paste_elements_and_image_handling(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.client.force_login(self.reporter_user)

        # 1. Talep oluşturma sayfasında paste dropzone ve preview alanlarının varlığı
        create_resp = self.client.get(reverse("project_ticket_create", kwargs={"project_id": self.project.id}))
        self.assertEqual(create_resp.status_code, 200)
        self.assertContains(create_resp, "paste-dropzone")
        self.assertContains(create_resp, "Ctrl+V")
        self.assertContains(create_resp, "pasted-images-preview")

        # 2. Panodan yapıştırılan isimlendirilmiş bir ekran görüntüsünü ticket oluştururken yükleme
        pasted_img = SimpleUploadedFile("ekran_goruntusu_20261007_134500_1.png", b"\x89PNG\r\n\x1a\nfakeimagecontent", content_type="image/png")
        post_resp = self.client.post(
            reverse("project_ticket_create", kwargs={"project_id": self.project.id}),
            {
                "project": self.project.id,
                "ticket_type": ProjectTicket.TYPE_BUG,
                "title": "Paste Test Talebi",
                "description": "Panodan yapıştırma testi açıklaması",
                "priority": ProjectTicket.PRIORITY_MEDIUM,
                "attachments": [pasted_img],
            },
            follow=True,
        )
        self.assertEqual(post_resp.status_code, 200)
        ticket = ProjectTicket.objects.get(project=self.project, title="Paste Test Talebi")
        self.assertEqual(ticket.attachments.count(), 1)
        att = ticket.attachments.first()
        self.assertTrue(att.is_image)
        self.assertIn("ekran_goruntusu", att.filename)

        # 3. Detay sayfasında mesajlaşma paste önizleme ve detay paste dropzone varlığı
        detail_resp = self.client.get(reverse("ticket_detail", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "detail-paste-dropzone")
        self.assertContains(detail_resp, "chat-attachment-preview")
        self.assertContains(detail_resp, "Ctrl+V")

        # 4. Mesaj kutusuna yapıştırılan ekran görüntüsünün yüklenmesi
        pasted_chat_img = SimpleUploadedFile("ekran_goruntusu_chat_1.png", b"\x89PNG\r\n\x1a\nchatimagecontent", content_type="image/png")
        comment_resp = self.client.post(
            reverse("ticket_add_comment", kwargs={"ticket_id": ticket.id}),
            {
                "message": "İşte hatanın ekran görüntüsü:",
                "attachment": pasted_chat_img,
            },
            follow=True,
        )
        self.assertEqual(comment_resp.status_code, 200)
        comment = ticket.comments.filter(is_system_note=False).last()
        self.assertEqual(comment.message, "İşte hatanın ekran görüntüsü:")
        self.assertTrue(comment.attachment_is_image)
        self.assertIn("ekran_goruntusu_chat_1", comment.attachment.name)

    def test_create_ticket_without_project_for_app(self):
        self.client.force_login(self.reporter_user)

        # 1. Yeni talep ekranında proje seçimi alanı olmamalı
        get_resp = self.client.get(reverse("ticket_create"))
        self.assertEqual(get_resp.status_code, 200)
        self.assertNotContains(get_resp, 'name="project"')
        self.assertContains(get_resp, "Kanban Project Manager uygulaması için")

        # 2. Proje alanı olmadan talep açılabilmeli
        post_resp = self.client.post(
            reverse("ticket_create"),
            {
                "ticket_type": ProjectTicket.TYPE_FEATURE,
                "title": "Karanlık mod desteği eklensin",
                "description": "Kanban Project Manager arayüzü için koyu tema isteği.",
                "priority": ProjectTicket.PRIORITY_MEDIUM,
            },
            follow=True,
        )
        self.assertEqual(post_resp.status_code, 200)
        ticket = ProjectTicket.objects.get(title="Karanlık mod desteği eklensin")
        self.assertIsNone(ticket.project)
        self.assertEqual(ticket.ticket_code, f"KPM-T{ticket.id}")
        self.assertEqual(ticket.reporter, self.reporter_user)

        # 3. Liste ekranında listelenmeli ve KPM rozeti görülmeli
        list_resp = self.client.get(reverse("ticket_list"))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, "Karanlık mod desteği eklensin")
        self.assertContains(list_resp, "KPM")

        # 4. Detay sayfasında sorunsuz görüntülenmeli
        detail_resp = self.client.get(reverse("ticket_detail", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Kanban Project Manager")
        self.assertContains(detail_resp, f"KPM-T{ticket.id}")

    def test_subtasks_inherit_and_sync_sprint(self):
        sprint = Sprint.objects.create(
            project=self.project,
            name="Sprint Test Subtasks",
            status=Sprint.STATUS_ACTIVE,
            start_date=timezone.now().date(),
            duration=Sprint.DURATION_2_WEEKS,
        )
        # 1. Ana işin sprint'i varken bölünmesi: alt görev sprint_id'yi devralmalı
        parent_card = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Ana Görev 1",
            difficulty_level=13,
            sprint=sprint,
        )
        self.client.force_login(self.admin)
        split_resp = self.client.post(
            reverse("card_split", kwargs={"project_id": self.project.id, "card_id": parent_card.id}),
            {"title": "Alt Görev A", "difficulty_level": 5, "description": "Detay A"},
        )
        self.assertEqual(split_resp.status_code, 302)
        sub_a = parent_card.sub_tasks.first()
        self.assertIsNotNone(sub_a)
        self.assertEqual(sub_a.sprint_id, sprint.id)

        # 2. Ana işin sprint'i sonradan değiştiğinde veya kaydedildiğinde alt görevler senkronize olmalı
        sprint_2 = Sprint.objects.create(
            project=self.project,
            name="Sprint 2",
            status=Sprint.STATUS_PLANNING,
            start_date=timezone.now().date() + datetime.timedelta(days=15),
            duration=Sprint.DURATION_2_WEEKS,
        )
        parent_card.sprint = sprint_2
        parent_card.save()

        sub_a.refresh_from_db()
        self.assertEqual(sub_a.sprint_id, sprint_2.id)

    def test_sprint_board_renders_subtasks_details_and_filter(self):
        sprint = Sprint.objects.create(
            project=self.project,
            name="Sprint UI Test",
            status=Sprint.STATUS_ACTIVE,
            start_date=timezone.now().date(),
            duration=Sprint.DURATION_2_WEEKS,
        )
        parent = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Ana İş - E-Belge",
            difficulty_level=0,
            sprint=sprint,
        )
        sub1 = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Alt Görev 1 - Ekran Tasarımı",
            difficulty_level=5,
            sprint=sprint,
            parent_card=parent,
        )
        sub2 = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="Alt Görev 2 - Servis Entegrasyonu",
            difficulty_level=8,
            sprint=sprint,
            parent_card=parent,
        )

        self.client.force_login(self.admin)
        resp = self.client.get(reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(resp.status_code, 200)

        # Filtre butonları
        self.assertContains(resp, "board-filter-bar")
        self.assertContains(resp, "Sadece Ana İşler")
        self.assertContains(resp, "Sadece Alt Görevler")

        # Alt görev panel ve detayları
        self.assertContains(resp, "Alt Görev 1 - Ekran Tasarımı")
        self.assertContains(resp, "Alt Görev 2 - Servis Entegrasyonu")
        self.assertContains(resp, "2 Alt Görev")
        self.assertContains(resp, "card-subtasks-panel")
        self.assertContains(resp, "subtask-parent-ref")

    def test_ticket_edit_permissions_and_update(self):
        ticket = ProjectTicket.objects.create(
            project=self.project,
            ticket_type=ProjectTicket.TYPE_BUG,
            title="Orijinal Başlık",
            description="Orijinal Açıklama",
            reporter=self.reporter_user,
            priority=ProjectTicket.PRIORITY_MEDIUM,
            status=ProjectTicket.STATUS_OPEN,
        )

        # 1. Yetkisiz kullanıcı (başka bir programcı - ne admin ne PM ne de reporter)
        other_user = User.objects.create_user(username="other_dev", password="p", email="other@e.com", role=self.prog_role)
        from .models import ProjectMember
        ProjectMember.objects.create(project=self.project, user=other_user)
        self.client.force_login(other_user)
        resp_other = self.client.get(reverse("ticket_edit", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(resp_other.status_code, 403)

        resp_other_post = self.client.post(
            reverse("ticket_edit", kwargs={"ticket_id": ticket.id}),
            {"ticket_type": "bug", "title": "Hack Başlık", "priority": "high"},
        )
        self.assertEqual(resp_other_post.status_code, 403)

        # Yetkisiz kullanıcı detay sayfasına erişebilir fakat düzenle butonunu göremez
        resp_detail_unauth = self.client.get(reverse("ticket_detail", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(resp_detail_unauth.status_code, 200)
        self.assertFalse(resp_detail_unauth.context.get("can_edit_ticket"))
        self.assertNotContains(resp_detail_unauth, reverse("ticket_edit", kwargs={"ticket_id": ticket.id}))

        # 2. İşi açan kullanıcı (reporter) düzenleyebilmeli
        self.client.force_login(self.reporter_user)
        resp_rep_get = self.client.get(reverse("ticket_edit", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(resp_rep_get.status_code, 200)
        self.assertContains(resp_rep_get, "Talebi Düzenle")
        self.assertContains(resp_rep_get, "Orijinal Başlık")

        resp_rep_post = self.client.post(
            reverse("ticket_edit", kwargs={"ticket_id": ticket.id}),
            {
                "ticket_type": ProjectTicket.TYPE_FEATURE,
                "title": "Reporter Tarafından Güncellenen Başlık",
                "description": "Yeni Açıklama",
                "priority": ProjectTicket.PRIORITY_HIGH,
                "assignee": self.dev_user.id,
            },
            follow=True,
        )
        self.assertEqual(resp_rep_post.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Reporter Tarafından Güncellenen Başlık")
        self.assertEqual(ticket.description, "Yeni Açıklama")
        self.assertEqual(ticket.ticket_type, ProjectTicket.TYPE_FEATURE)
        self.assertEqual(ticket.priority, ProjectTicket.PRIORITY_HIGH)
        self.assertEqual(ticket.assignee, self.dev_user)
        self.assertTrue(ticket.comments.filter(is_system_note=True, message__contains="Talep detayları güncellendi").exists())

        # Detay sayfasında düzenle butonu görünmeli
        resp_detail_rep = self.client.get(reverse("ticket_detail", kwargs={"ticket_id": ticket.id}))
        self.assertTrue(resp_detail_rep.context.get("can_edit_ticket"))
        self.assertContains(resp_detail_rep, reverse("ticket_edit", kwargs={"ticket_id": ticket.id}))

        # 3. Proje Yöneticisi (PM) düzenleyebilmeli
        pm_user = User.objects.create_user(username="pm_user", password="p", email="pm@e.com", role=self.pm_role)
        ProjectMember.objects.create(project=self.project, user=pm_user)
        self.client.force_login(pm_user)
        resp_pm_get = self.client.get(reverse("ticket_edit", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(resp_pm_get.status_code, 200)

        resp_pm_post = self.client.post(
            reverse("ticket_edit", kwargs={"ticket_id": ticket.id}),
            {
                "ticket_type": ProjectTicket.TYPE_FEATURE,
                "title": "PM Tarafından Güncellenen Başlık",
                "description": "PM Açıklama",
                "priority": ProjectTicket.PRIORITY_URGENT,
            },
            follow=True,
        )
        self.assertEqual(resp_pm_post.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "PM Tarafından Güncellenen Başlık")

        # Projeye dahil olmayan başka bir PM bu projeye ait talebi düzenleyememeli
        pm_other = User.objects.create_user(username="pm_other", password="p", email="pmo@e.com", role=self.pm_role)
        self.client.force_login(pm_other)
        resp_pm_other = self.client.get(reverse("ticket_edit", kwargs={"ticket_id": ticket.id}))
        self.assertEqual(resp_pm_other.status_code, 403)

        # 4. Admin düzenleyebilmeli ve bağlı kartı güncelleştirmeli
        card = KanbanCard.objects.create(
            project=self.project,
            column=self.col_todo,
            title="[İstek] PM Tarafından Güncellenen Başlık",
            description="PM Açıklama",
        )
        ticket.card = card
        ticket.save()

        self.client.force_login(self.admin)
        resp_admin_post = self.client.post(
            reverse("ticket_edit", kwargs={"ticket_id": ticket.id}),
            {
                "ticket_type": ProjectTicket.TYPE_IMPROVEMENT,
                "title": "Admin Son Başlık",
                "description": "Admin Son Açıklama",
                "priority": ProjectTicket.PRIORITY_LOW,
            },
            follow=True,
        )
        self.assertEqual(resp_admin_post.status_code, 200)
        ticket.refresh_from_db()
        self.assertEqual(ticket.title, "Admin Son Başlık")
        card.refresh_from_db()
        self.assertEqual(card.description, "Admin Son Açıklama")
        self.assertIn("Admin Son Başlık", card.title)


class JiraMarkupAndColorFormattingTests(TestCase):
    def test_jira_markup_color_formatting(self):
        from kanbanapp.templatetags.jira_filters import render_jira_markup, render_jira_preview, sanitize_color

        # 1. sanitize_color kontrolleri
        self.assertEqual(sanitize_color("#FF0000"), "#FF0000")
        self.assertEqual(sanitize_color("#f00"), "#f00")
        self.assertEqual(sanitize_color("red"), "red")
        self.assertEqual(sanitize_color("color=#0052CC"), "#0052CC")
        self.assertEqual(sanitize_color("javascript:alert(1)"), "")
        self.assertEqual(sanitize_color(""), "")

        # 2. Kullanıcının tam belirttiği örnek:
        # {color:#FF0000}\n\nAşağıda belirtilenlerin ivedilikle yapılmasını rica ederim.{color}
        sample_input = "{color:#FF0000}\n\nAşağıda belirtilenlerin ivedilikle yapılmasını rica ederim.{color}"
        rendered = render_jira_markup(sample_input)

        # {color:...} ve {color} etiketleri kesinlikle görünmemeli
        self.assertNotIn("{color:#FF0000}", rendered)
        self.assertNotIn("{color}", rendered)
        self.assertNotIn("{/color}", rendered)

        # Renk stili uygulanmış olmalı
        self.assertIn('style="color: #FF0000;"', rendered)
        self.assertIn("Aşağıda belirtilenlerin ivedilikle yapılmasını rica ederim.", rendered)

        # 3. İsimlendirilmiş renk
        named_input = "{color:blue}Mavi renkli metin{color}"
        rendered_named = render_jira_markup(named_input)
        self.assertNotIn("{color:blue}", rendered_named)
        self.assertIn('style="color: blue;"', rendered_named)
        self.assertIn("Mavi renkli metin", rendered_named)

        # 4. Stray / bozuk unclosed tag temizliği
        unclosed_input = "{color:#00ff00}Yeşil metin"
        rendered_unclosed = render_jira_markup(unclosed_input)
        self.assertNotIn("{color:#00ff00}", rendered_unclosed)
        self.assertIn('style="color: #00ff00;"', rendered_unclosed)
        self.assertIn("Yeşil metin", rendered_unclosed)

        # 5. render_jira_preview kontrolü (kart özetleri ve listeler için)
        preview_input = "{color:#FF0000}Acil Hata!{color} Lütfen hemen ilgilenin."
        rendered_preview = render_jira_preview(preview_input, 100)
        self.assertNotIn("{color:#FF0000}", rendered_preview)
        self.assertNotIn("{color}", rendered_preview)
        self.assertIn('style="color: #FF0000;', rendered_preview)
        self.assertIn("Acil Hata!", rendered_preview)
        self.assertIn("Lütfen hemen ilgilenin.", rendered_preview)

    def test_jira_markup_color_syntax_variants(self):
        from kanbanapp.templatetags.jira_filters import render_jira_markup, render_jira_preview, render_jira_inline

        # Semicolon ve quotes varyantları
        self.assertIn('style="color: #FF0000;"', render_jira_markup('{color:#FF0000;}Noktalı virgüllü{color}'))
        self.assertIn('style="color: #FF0000;"', render_jira_markup('{color:"#FF0000"}Çift tırnaklı{color}'))
        self.assertIn('style="color: #FF0000;"', render_jira_markup("{color:'#FF0000'}Tek tırnaklı{color}"))

        # Çok satırlı ve kapanmamış renk etiketi
        unclosed_multi = "{color:#FF0000}\n\nAşağıda belirtilenlerin ivedilikle yapılmasını rica ederim."
        res_unclosed = render_jira_markup(unclosed_multi)
        self.assertNotIn("{color:#FF0000}", res_unclosed)
        self.assertIn('style="color: #FF0000;"', res_unclosed)
        self.assertIn("Aşağıda belirtilenlerin ivedilikle yapılmasını rica ederim.", res_unclosed)

        # Kapanış etiketi {color:#FF0000} veya {/color} olanlar
        self.assertIn('style="color: #FF0000;"', render_jira_markup('{color:#FF0000}Metin{/color}'))
        self.assertIn('style="color: #FF0000;"', render_jira_markup('{color:#FF0000}Metin{color:#FF0000}'))

        # Aynı satırda birden fazla renk
        multi_colors = "{color:#FF0000}Kırmızı{color} ve {color:#0000FF}Mavi{color}"
        res_multi = render_jira_markup(multi_colors)
        self.assertIn('style="color: #FF0000;"', res_multi)
        self.assertIn('style="color: #0000FF;"', res_multi)
        self.assertNotIn("{color", res_multi)

        # render_jira_inline testi (kart başlıkları ve kısa etiketler için)
        inline_input = "{color:#FF0000}[ACİL]{color} Ödeme Ekranı Hatası"
        res_inline = render_jira_inline(inline_input)
        self.assertNotIn("{color:#FF0000}", res_inline)
        self.assertNotIn("{color}", res_inline)
        self.assertIn('style="color: #FF0000;', res_inline)
        self.assertIn("[ACİL]", res_inline)
        self.assertIn("Ödeme Ekranı Hatası", res_inline)

    def test_board_view_renders_jira_colors_without_raw_tags(self):
        from .models import Role, Project, KanbanColumn, KanbanCard
        admin_role, _ = Role.objects.get_or_create(slug="admin", defaults={"name": "Admin", "level": Role.LEVEL_ADMIN})
        user = User.objects.create_superuser(username="board_color_admin", password="p", email="bca@e.com", role=admin_role)
        project = Project.objects.create(key="COLP", name="Color Project", created_by=user)
        col = KanbanColumn.objects.create(project=project, name="Yapılacak", position=0)

        card = KanbanCard.objects.create(
            project=project,
            column=col,
            title="{color:#FF0000}[ACİL]{color} Veri Aktarım Hatası",
            description="{color:#FF0000}\n\nAşağıda belirtilenlerin ivedilikle yapılmasını rica ederim.{color}",
        )

        client = Client()
        client.force_login(user)
        resp = client.get(reverse("board", kwargs={"project_id": project.id}))
        self.assertEqual(resp.status_code, 200)

        content = resp.content.decode("utf-8")
        # Formatlama etiketleri ham olarak GÖRÜNMEMELİ
        self.assertNotIn("{color:#FF0000}", content)
        self.assertNotIn("{color}", content)

        # Renk stili uygulanmış OLMALI
        self.assertIn("color: #FF0000;", content)
        self.assertIn("Aşağıda belirtilenlerin ivedilikle yapılmasını rica ederim.", content)
        self.assertIn("[ACİL]", content)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class ThemeManagementTests(TestCase):
    def setUp(self):
        self.admin_role = Role.objects.create(name="Admin", slug="admin", level=Role.LEVEL_ADMIN)
        self.prog_role = Role.objects.create(name="Proje Programcısı", slug="prog", level=Role.LEVEL_PROGRAMMER)

        self.admin_user = User.objects.create_superuser(username="theme_admin", password="p", email="tadmin@e.com", role=self.admin_role)
        self.prog_user = User.objects.create_user(username="theme_dev", password="p", email="tdev@e.com", role=self.prog_role)

        self.client = Client()

        from .models import Theme, ensure_default_themes
        ensure_default_themes()
        self.dark_theme = Theme.objects.get(code="dark")
        self.light_theme = Theme.objects.get(code="light")

    def test_theme_list_access_permissions(self):
        # 1. Non-admin forbidden
        self.client.force_login(self.prog_user)
        resp = self.client.get(reverse("theme_list"))
        self.assertEqual(resp.status_code, 403)

        # 2. Admin can view theme list
        self.client.force_login(self.admin_user)
        resp = self.client.get(reverse("theme_list"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8")
        self.assertIn("Karanlık (Varsayılan)", content)
        self.assertIn("Açık Tema", content)
        self.assertIn("Yeni Tema Ekle", content)

    def test_admin_create_new_theme(self):
        self.client.force_login(self.admin_user)
        create_resp = self.client.post(
            reverse("theme_create"),
            {
                "name": "Gün Batımı",
                "code": "sunset",
                "is_active": "1",
                "bg_color": "#1a0b2e",
                "bg_soft": "#2d124d",
                "card_bg": "#381765",
                "card_hover": "#4a1e84",
                "border_color": "#5b24a3",
                "text_color": "#fdf4ff",
                "text_muted": "#f0abfc",
                "primary_color": "#d946ef",
                "primary_hover": "#c026d3",
            },
        )
        self.assertEqual(create_resp.status_code, 302)
        from .models import Theme
        sunset = Theme.objects.get(code="sunset")
        self.assertEqual(sunset.name, "Gün Batımı")
        self.assertEqual(sunset.primary_color, "#d946ef")

    def test_admin_edit_existing_theme(self):
        self.client.force_login(self.admin_user)
        edit_resp = self.client.post(
            reverse("theme_edit", kwargs={"theme_id": self.light_theme.id}),
            {
                "name": "Açık Tema Düzenlenmiş",
                "code": "light",
                "is_active": "1",
                "bg_color": "#ffffff",
                "bg_soft": "#f8fafc",
                "card_bg": "#ffffff",
                "card_hover": "#f1f5f9",
                "border_color": "#e2e8f0",
                "text_color": "#000000",
                "text_muted": "#475569",
                "primary_color": "#2563eb",
                "primary_hover": "#1d4ed8",
            },
        )
        self.assertEqual(edit_resp.status_code, 302)
        self.light_theme.refresh_from_db()
        self.assertEqual(self.light_theme.name, "Açık Tema Düzenlenmiş")
        self.assertEqual(self.light_theme.text_color, "#000000")

    def test_set_default_theme_unsets_other_defaults(self):
        self.client.force_login(self.admin_user)
        self.assertTrue(self.dark_theme.is_default)
        self.assertFalse(self.light_theme.is_default)

        set_resp = self.client.post(reverse("theme_set_default", kwargs={"theme_id": self.light_theme.id}))
        self.assertEqual(set_resp.status_code, 302)

        self.dark_theme.refresh_from_db()
        self.light_theme.refresh_from_db()
        self.assertFalse(self.dark_theme.is_default)
        self.assertTrue(self.light_theme.is_default)

    def test_cannot_delete_default_theme(self):
        self.client.force_login(self.admin_user)
        del_resp = self.client.post(reverse("theme_delete", kwargs={"theme_id": self.dark_theme.id}))
        self.assertEqual(del_resp.status_code, 302)
        from .models import Theme
        self.assertTrue(Theme.objects.filter(id=self.dark_theme.id).exists())

    def test_delete_non_default_theme(self):
        self.client.force_login(self.admin_user)
        del_resp = self.client.post(reverse("theme_delete", kwargs={"theme_id": self.light_theme.id}))
        self.assertEqual(del_resp.status_code, 302)
        from .models import Theme
        self.assertFalse(Theme.objects.filter(id=self.light_theme.id).exists())

    def test_user_theme_selection_applies_styles_to_page(self):
        self.client.force_login(self.prog_user)
        select_resp = self.client.post(
            reverse("theme_select"),
            {"theme_id": self.light_theme.id, "next": reverse("dashboard")},
        )
        self.assertEqual(select_resp.status_code, 302)

        # Dashboard contains the light theme css variables injected in active-theme-styles
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        content = dash_resp.content.decode("utf-8")
        self.assertIn("active-theme-styles", content)
        self.assertIn(f"--bg: {self.light_theme.bg_color};", content)
        self.assertIn(f"--primary: {self.light_theme.primary_color};", content)


class ProjectJqlAndCardCommentsTests(TestCase):
    def setUp(self):
        from .models import ensure_default_roles
        ensure_default_roles()
        self.admin = User.objects.create_superuser(username="admin_jql", email="admin_jql@example.com", password="pass")
        self.pm_user = User.objects.create_user(username="pm_user", email="pm_user@example.com", password="pass")
        self.pm_role = Role.objects.get(level=2)
        self.pm_user.role = self.pm_role
        self.pm_user.save()

        self.dev_user = User.objects.create_user(username="dev_user", email="dev_user@example.com", password="pass")
        self.dev_role = Role.objects.get(level=3)
        self.dev_user.role = self.dev_role
        self.dev_user.save()

        self.other_user = User.objects.create_user(username="other_user", email="other_user@example.com", password="pass")
        self.other_user.role = self.dev_role
        self.other_user.save()

        self.conn = JiraConnection.objects.create(
            name="Test Jira", host="https://jira.example.local", username="user", password="pwd", is_default=True,
            created_by=self.admin,
        )
        self.project = Project.objects.create(
            name="JQL Project",
            key="JQLPRJ",
            jira_connection=self.conn,
            default_jql='project = "JQLPRJ" AND statusCategory != Done',
            jql_max_results=80,
        )
        self.column = KanbanColumn.objects.create(project=self.project, name="To Do", position=0)
        self.project.project_members.create(user=self.pm_user)
        self.project.project_members.create(user=self.dev_user)
        self.project.project_members.create(user=self.other_user)
        self.card = KanbanCard.objects.create(
            project=self.project,
            column=self.column,
            title="Task 1",
            jira_key="JQLPRJ-101",
            assignee=self.dev_user,
        )

    def test_project_default_jql_and_max_results(self):
        self.assertEqual(self.project.get_default_jql(), 'project = "JQLPRJ" AND statusCategory != Done')
        self.assertEqual(self.project.get_effective_max_results(), 80)

        # Fallback when default_jql is empty
        empty_project = Project.objects.create(name="Empty JQL", key="EMPTYKEY")
        self.assertEqual(empty_project.get_default_jql(), 'project = "EMPTYKEY"')
        self.assertEqual(empty_project.get_effective_max_results(), 100)

    def test_kanban_card_import_uses_project_default_jql_and_max_results(self):
        from unittest.mock import patch
        self.client.force_login(self.admin)
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=[]):
            resp = self.client.get(reverse("kanban_card_import_jira", kwargs={"project_id": self.project.id}))
            self.assertEqual(resp.status_code, 200)
            content = resp.content.decode("utf-8")
            self.assertIn('project = &quot;JQLPRJ&quot; AND statusCategory != Done', content)
            self.assertIn('value="80"', content)
            self.assertIn("table-quick-search", content)
            self.assertIn("filterIssuesTable", content)

    def test_card_comment_creation_and_permissions(self):
        from .models import CardComment
        self.client.force_login(self.dev_user)

        # Developer adds comment
        resp = self.client.post(
            reverse("card_comment_add", kwargs={"project_id": self.project.id, "card_id": self.card.id}),
            {"comment": "Geliştirme aşamasında backend API entegrasyonu tamamlandı."},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(CardComment.objects.filter(card=self.card).count(), 1)
        comment = CardComment.objects.first()
        self.assertEqual(comment.author, self.dev_user)
        self.assertTrue(comment.can_edit(self.dev_user))
        self.assertTrue(comment.can_delete(self.dev_user))

        # Another developer cannot edit or delete it
        self.assertFalse(comment.can_edit(self.other_user))
        self.assertFalse(comment.can_delete(self.other_user))

        # PM and Admin can edit and delete it
        self.assertTrue(comment.can_edit(self.pm_user))
        self.assertTrue(comment.can_delete(self.pm_user))
        self.assertTrue(comment.can_edit(self.admin))
        self.assertTrue(comment.can_delete(self.admin))

    def test_card_comment_edit_and_delete_views(self):
        from .models import CardComment
        comment = CardComment.objects.create(
            card=self.card,
            author=self.dev_user,
            comment="İlk yorum",
        )

        # Unrelated user cannot edit
        self.client.force_login(self.other_user)
        resp_bad = self.client.post(
            reverse("card_comment_edit", kwargs={"project_id": self.project.id, "card_id": self.card.id, "comment_id": comment.id}),
            {"comment": "Yetkisiz düzenleme"},
        )
        self.assertEqual(resp_bad.status_code, 403)

        # Author can edit
        self.client.force_login(self.dev_user)
        resp_edit = self.client.post(
            reverse("card_comment_edit", kwargs={"project_id": self.project.id, "card_id": self.card.id, "comment_id": comment.id}),
            {"comment": "Güncellenmiş yorum"},
        )
        self.assertEqual(resp_edit.status_code, 302)
        comment.refresh_from_db()
        self.assertEqual(comment.comment, "Güncellenmiş yorum")

        # PM can delete
        self.client.force_login(self.pm_user)
        resp_del = self.client.post(
            reverse("card_comment_delete", kwargs={"project_id": self.project.id, "card_id": self.card.id, "comment_id": comment.id}),
        )

class ProjectBoundSprintTests(TestCase):
    """Sprints are strictly bound to projects, only cards from the project can be added."""

    def setUp(self):
        from .models import ensure_default_roles
        self.client = Client()
        Role.objects.all().delete()
        ensure_default_roles()
        self.admin = User.objects.create_superuser(username="sprint_admin", password="p")
        self.project1 = Project.objects.create(key="PR1", name="Proje 1", created_by=self.admin)
        self.project2 = Project.objects.create(key="PR2", name="Proje 2", created_by=self.admin)

        self.col1 = KanbanColumn.objects.create(project=self.project1, name="P1 Todo", position=0)
        self.col2 = KanbanColumn.objects.create(project=self.project2, name="P2 Todo", position=0)

        self.sprint1 = Sprint.objects.create(project=self.project1, name="Sprint 1", capacity=20)
        self.sprint2 = Sprint.objects.create(project=self.project2, name="Sprint 2", capacity=20)

        self.card1 = KanbanCard.objects.create(
            project=self.project1,
            column=self.col1,
            title="Card 1 (P1)",
            jira_key="PR1-1",
            difficulty_level=5,
        )
        self.card2 = KanbanCard.objects.create(
            project=self.project2,
            column=self.col2,
            title="Card 2 (P2)",
            jira_key="PR2-1",
            difficulty_level=8,
        )
        self.client.force_login(self.admin)

    def test_cannot_assign_sprint_from_different_project_in_model(self):
        from django.core.exceptions import ValidationError
        self.card1.sprint = self.sprint2  # sprint2 belongs to project2, card1 belongs to project1
        with self.assertRaises(ValidationError):
            self.card1.save()

    def test_sprint_add_card_view_adds_project_card(self):
        url = reverse("sprint_add_card", kwargs={"project_id": self.project1.id, "sprint_id": self.sprint1.id})
        resp = self.client.post(url, {"card_id": self.card1.id, "difficulty_level": "5"})
        self.assertEqual(resp.status_code, 302)
        self.card1.refresh_from_db()
        self.assertEqual(self.card1.sprint_id, self.sprint1.id)

    def test_sprint_add_card_view_ignores_outside_project_card(self):
        url = reverse("sprint_add_card", kwargs={"project_id": self.project1.id, "sprint_id": self.sprint1.id})
        # Try to add card2 (which belongs to project2) into project1 sprint
        resp = self.client.post(url, {"card_id": self.card2.id})
        self.assertEqual(resp.status_code, 302)
        self.card2.refresh_from_db()
        self.assertIsNone(self.card2.sprint)

    def test_sprint_remove_card_view_unassigns_from_sprint(self):
        self.card1.sprint = self.sprint1
        self.card1.save()

        url = reverse("sprint_remove_card", kwargs={"project_id": self.project1.id, "sprint_id": self.sprint1.id, "card_id": self.card1.id})
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.card1.refresh_from_db()
        self.assertIsNone(self.card1.sprint)
        # Card still belongs to project1
        self.assertEqual(self.card1.project_id, self.project1.id)

    def test_sprint_board_renders_available_project_cards_in_modal(self):
        url = reverse("sprint_board", kwargs={"project_id": self.project1.id, "sprint_id": self.sprint1.id})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Projeden Kart Ekle")
        self.assertIn(self.card1, resp.context["available_project_cards"])
        # card2 from project2 must NOT be in available_project_cards
        self.assertNotIn(self.card2, resp.context["available_project_cards"])

    def test_planning_sprints_visible_on_dashboard_and_board(self):
        # self.sprint1 default status is STATUS_PLANNING
        self.assertEqual(self.sprint1.status, Sprint.STATUS_PLANNING)

        # Dashboard view should show planning sprints
        dash_resp = self.client.get(reverse("dashboard"))
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn(self.sprint1, dash_resp.context["planning_sprints"])
        self.assertContains(dash_resp, "Planlama Aşamasındaki Sprintler")
        self.assertContains(dash_resp, self.sprint1.name)

        # Board view should show planning sprint in header and select options
        board_resp = self.client.get(reverse("board", kwargs={"project_id": self.project1.id}))
        self.assertEqual(board_resp.status_code, 200)
        self.assertEqual(board_resp.context["planning_sprint"], self.sprint1)
        self.assertContains(board_resp, "Planlanan:")
        self.assertContains(board_resp, self.sprint1.name)

    def test_project_edit_allowed_for_manager(self):
        edit_url = reverse("project_edit", kwargs={"project_id": self.project1.id})
        # Admin can access
        resp = self.client.get(edit_url)
        self.assertEqual(resp.status_code, 200)

        # Admin updates project settings
        post_resp = self.client.post(edit_url, {
            "name": "Proje 1 Güncel",
            "key": "PR1",
            "default_jql": "project = PR1 AND status != Done",
            "jql_max_results": 75,
        })
        self.assertEqual(post_resp.status_code, 302)
        self.project1.refresh_from_db()
        self.assertEqual(self.project1.name, "Proje 1 Güncel")
        self.assertEqual(self.project1.default_jql, "project = PR1 AND status != Done")
        self.assertEqual(self.project1.jql_max_results, 75)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class DashboardSummarySprintDatesAndActivityTests(TestCase):
    """Ticket #4, #5, #6, #7 — dashboard özeti, aktivite akışı, sprint tarihleri, kart sayaçları."""

    def setUp(self):
        self.user = User.objects.create_superuser(username="dadmin", password="pass12345")
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(key="DSH", name="Dashboard Test", created_by=self.user)
        self.todo = KanbanColumn.objects.create(project=self.project, name="To Do", status_type="custom", position=0)
        self.doing = KanbanColumn.objects.create(project=self.project, name="In Progress", status_type="custom", position=1)
        self.done = KanbanColumn.objects.create(project=self.project, name="Done", status_type="custom", position=2)

    def _make_card(self, title, column):
        return KanbanCard.objects.create(project=self.project, column=column, title=title, is_extra=True)

    # --- Ticket #6: sprint tarihleri ---
    def test_sprint_end_date_days_left_and_overdue(self):
        start = datetime.date.today() - datetime.timedelta(days=20)
        sprint = Sprint.objects.create(
            project=self.project, name="S-Overdue",
            start_date=start, duration=Sprint.DURATION_2_WEEKS,
            status=Sprint.STATUS_ACTIVE,
        )
        self.assertEqual(sprint.end_date, start + datetime.timedelta(days=14))
        self.assertEqual(sprint.days_left, (sprint.end_date - datetime.date.today()).days)
        self.assertTrue(sprint.is_overdue)
        self.assertLess(sprint.days_left, 0)

        free_sprint = Sprint.objects.create(
            project=self.project, name="S-Free",
            start_date=start, duration=Sprint.DURATION_FREE,
            status=Sprint.STATUS_ACTIVE,
        )
        self.assertIsNone(free_sprint.end_date)
        self.assertIsNone(free_sprint.days_left)
        self.assertFalse(free_sprint.is_overdue)

        no_date = Sprint.objects.create(project=self.project, name="S-NoDate", status=Sprint.STATUS_ACTIVE)
        self.assertIsNone(no_date.end_date)
        self.assertIsNone(no_date.days_left)

    # --- Ticket #7: kart sayaçları ---
    def test_project_and_sprint_card_counts(self):
        self._make_card("Yapılacak iş", self.todo)
        self._make_card("Devam eden iş", self.doing)
        self._make_card("Tamamlanan iş", self.done)
        self._make_card("Tamamlanmış ek iş", self.done)

        sprint = Sprint.objects.create(project=self.project, name="S-Counts", status=Sprint.STATUS_ACTIVE)
        KanbanCard.objects.filter(project=self.project).update(sprint=sprint)

        total, done, doing, todo = self.project.card_counts
        self.assertEqual(total, 4)
        self.assertEqual(done, 2)
        self.assertEqual(doing, 1)
        self.assertEqual(todo, 1)

        self.assertEqual(sprint.card_counts, (4, 2, 1, 1))
        self.assertEqual(self.project.active_sprints_count, 1)

    # --- Ticket #4: dashboard özeti ---
    def test_dashboard_summary_values(self):
        self._make_card("todo-1", self.todo)
        self._make_card("doing-1", self.doing)
        self._make_card("done-1", self.done)

        # Geciken: aktif sprintin bitişi geçmiş + iş tamamlanmamış
        overdue_sprint = Sprint.objects.create(
            project=self.project, name="Gecikmiş",
            start_date=datetime.date.today() - datetime.timedelta(days=30),
            duration=Sprint.DURATION_1_WEEK, status=Sprint.STATUS_ACTIVE,
        )
        KanbanCard.objects.filter(title="doing-1").update(sprint=overdue_sprint)

        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.status_code, 200)
        summary = resp.context["summary"]
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["done"], 1)
        self.assertEqual(summary["doing"], 1)
        self.assertEqual(summary["todo"], 1)
        self.assertEqual(summary["active_sprints"], 1)
        self.assertEqual(summary["overdue"], 1)
        self.assertContains(resp, "Geciken İş")
        self.assertContains(resp, "Toplam İş")

    # --- Ticket #5: aktivite akışı ---
    def test_sprint_status_change_is_logged_and_shown(self):
        sprint = Sprint.objects.create(project=self.project, name="S-Log", status=Sprint.STATUS_PLANNING)
        resp = self.client.post(
            reverse("sprint_edit", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}),
            {"name": "S-Log", "duration": Sprint.DURATION_2_WEEKS, "status": Sprint.STATUS_ACTIVE},
        )
        self.assertEqual(resp.status_code, 302)
        sprint.refresh_from_db()
        self.assertEqual(sprint.status, Sprint.STATUS_ACTIVE)

        log = ActivityLog.objects.filter(verb=ActivityLog.VERB_SPRINT_STATUS).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.actor, self.user)
        self.assertIn("başlattı", log.text)

        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, "Son Aktiviteler")
        self.assertContains(dash, "S-Log")

    def test_card_completion_and_ticket_create_are_logged(self):
        card = self._make_card("Bitirilecek iş", self.doing)
        resp = self.client.post(
            reverse("kanban_card_move", kwargs={"project_id": self.project.id, "card_id": card.id}),
            {"column_id": self.done.id},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(
            ActivityLog.objects.filter(verb=ActivityLog.VERB_CARD_DONE, text__contains="Bitirilecek iş").exists()
        )

        tresp = self.client.post(
            reverse("ticket_create"),
            {"ticket_type": "bug", "title": "Dashboard özet hatalı", "description": "detay", "priority": "high"},
        )
        self.assertEqual(tresp.status_code, 302)
        self.assertTrue(ActivityLog.objects.filter(verb=ActivityLog.VERB_TICKET).exists())

        dash = self.client.get(reverse("dashboard"))
        self.assertContains(dash, "tamamladı")


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class SprintReportCardListTests(TestCase):
    """Sprint Raporu'nda bitme oranı dışında kartların listesi de görünmeli."""

    def setUp(self):
        self.user = User.objects.create_superuser(username="sradmin", password="pass12345")
        self.client = Client()
        self.client.force_login(self.user)
        self.project = Project.objects.create(key="SPR", name="Sprint Rapor Test", created_by=self.user)
        self.todo = KanbanColumn.objects.create(project=self.project, name="To Do", status_type="custom", position=0)
        self.done = KanbanColumn.objects.create(project=self.project, name="Done", status_type="custom", position=1)
        self.sprint = Sprint.objects.create(
            project=self.project, name="S-Report", status=Sprint.STATUS_ACTIVE,
            start_date=datetime.date.today(), duration=Sprint.DURATION_2_WEEKS,
        )

    def test_report_lists_each_card_with_done_status(self):
        KanbanCard.objects.create(project=self.project, column=self.todo, title="Açık iş", sprint=self.sprint, is_extra=True)
        KanbanCard.objects.create(project=self.project, column=self.done, title="Bitmiş iş", sprint=self.sprint, is_extra=True)

        resp = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id}))
        self.assertEqual(resp.status_code, 200)

        sprint_cards = resp.context["sprint_cards"]
        self.assertEqual(len(sprint_cards), 2)
        self.assertEqual(resp.context["done_cards_count"], 1)
        self.assertEqual(resp.context["pending_cards_count"], 1)

        self.assertContains(resp, "Sprint İşleri")
        self.assertContains(resp, "Açık iş")
        self.assertContains(resp, "Bitmiş iş")
        self.assertContains(resp, "Bitti")
        # Filtre butonları
        self.assertContains(resp, 'data-filter="done"')
        self.assertContains(resp, 'data-filter="todo"')

    def test_empty_sprint_shows_empty_message(self):
        resp = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Bu sprintte kart yok")

    def test_test_column_metrics_fill_and_completion(self):
        """Test kolonu varsa doluluk ve bitme oranı metrikleri hesaplanmalı."""
        test_col = KanbanColumn.objects.create(project=self.project, name="Test", status_type="custom", position=1)
        done_col = KanbanColumn.objects.create(project=self.project, name="Done", status_type="custom", position=2)

        KanbanCard.objects.create(project=self.project, column=self.todo, title="todo-1", sprint=self.sprint, is_extra=True)
        KanbanCard.objects.create(project=self.project, column=test_col, title="test-1", sprint=self.sprint, is_extra=True)
        KanbanCard.objects.create(project=self.project, column=test_col, title="test-2", sprint=self.sprint, is_extra=True)
        KanbanCard.objects.create(project=self.project, column=done_col, title="done-1", sprint=self.sprint, is_extra=True)

        resp = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id}))
        self.assertEqual(resp.status_code, 200)

        tm = resp.context["test_metrics"]
        self.assertTrue(tm["has_test_column"])
        self.assertEqual(tm["test_count"], 2)
        self.assertEqual(tm["reached_test"], 3)  # 2 testte + 1 bitmiş
        self.assertEqual(tm["fill_pct"], 50)     # 2 / 4 kart
        self.assertEqual(tm["completion_pct"], 33)  # 1 bitmiş / 3 test aşamasına ulaşan

        # Kart listesi durumları ve filtre
        statuses = {item["card"].title: item["status"] for item in resp.context["sprint_cards"]}
        self.assertEqual(statuses, {"todo-1": "todo", "test-1": "test", "test-2": "test", "done-1": "done"})

        self.assertContains(resp, "Test Durumu")
        self.assertContains(resp, "%50")          # doluluk büyük sayıda
        self.assertContains(resp, "testte")       # etiket: "testte"
        self.assertContains(resp, "test aşaması bitti")  # bitme alt satırda
        self.assertContains(resp, 'data-filter="test"')
        self.assertContains(resp, "Testte")

    def test_no_test_column_hides_test_metrics(self):
        resp = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id}))
        tm = resp.context["test_metrics"]
        self.assertFalse(tm["has_test_column"])
        self.assertEqual(tm["test_count"], 0)
        self.assertEqual(tm["completion_pct"], 0)
        self.assertNotContains(resp, "Test Durumu")

    def test_sprint_board_shows_test_metrics(self):
        """Test metrikleri sadece raporda değil sprint panosunda da görünmeli."""
        test_col = KanbanColumn.objects.create(project=self.project, name="Test", status_type="custom", position=1)
        done_col = KanbanColumn.objects.create(project=self.project, name="Done", status_type="custom", position=2)
        KanbanCard.objects.create(project=self.project, column=test_col, title="pano-test-1", sprint=self.sprint, is_extra=True)
        KanbanCard.objects.create(project=self.project, column=done_col, title="pano-done-1", sprint=self.sprint, is_extra=True)

        url = reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)

        tm = resp.context["test_metrics"]
        self.assertTrue(tm["has_test_column"])
        self.assertEqual(tm["test_count"], 1)
        self.assertEqual(tm["completion_pct"], 50)  # 1 bitmiş / (1 bitmiş + 1 testte)

        self.assertContains(resp, "Test Durumu")
        self.assertContains(resp, "%50 testte")   # büyük sayı = tüm işin testte olan oranı
        self.assertContains(resp, "1/2</strong> iş testte")
        self.assertContains(resp, "test aşaması bitti")  # bitme alt satırda

    def test_cozulmus_column_counts_as_done(self):
        """'Çözülmüş' kolonu da bitmiştir: iş bittiyse testi de bitmiş sayılır."""
        test_col = KanbanColumn.objects.create(project=self.project, name="Test", status_type="custom", position=1)
        done_col = KanbanColumn.objects.create(project=self.project, name="Çözülmüş", status_type="custom", position=2)
        KanbanCard.objects.create(project=self.project, column=test_col, title="testteki-is", sprint=self.sprint, is_extra=True)
        KanbanCard.objects.create(project=self.project, column=done_col, title="bitmis-is", sprint=self.sprint, is_extra=True)

        resp = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id}))
        tm = resp.context["test_metrics"]
        self.assertEqual(tm["done_count"], 1)
        self.assertEqual(tm["test_count"], 1)
        self.assertEqual(tm["completion_pct"], 50)  # 1 bitmiş / (1 bitmiş + 1 testte)

        statuses = {item["card"].title: item["status"] for item in resp.context["sprint_cards"]}
        self.assertEqual(statuses["bitmis-is"], "done")

        # Pano da aynı görmeli
        board = self.client.get(reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id}))
        self.assertEqual(board.context["test_metrics"]["done_count"], 1)
        self.assertContains(board, "%50 testte")

    def test_sprint_board_hides_test_panel_without_test_column(self):
        url = reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": self.sprint.id})
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context["test_metrics"]["has_test_column"])
        self.assertNotContains(resp, "Test Durumu")


class HealthEndpointTests(TestCase):
    """Dışarıdan gelen /health taramaları 404 yerine 200 dönmeli."""

    def test_health_ok_without_login(self):
        for url in ("/health/", "/health"):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)
            data = resp.json()
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["database"], "ok")

    def test_health_redirects_anonymous_users_nowhere(self):
        self.client.logout()
        resp = self.client.get("/health/", follow=False)
        self.assertNotIn("login", resp["Location"] if resp.status_code == 302 else "")


class NotFoundLoggingTests(TestCase):
    """Bilinmeyen yollara gelen istekler IP/UA/referrer ile kaydedilmeli."""

    def test_404_is_logged_with_client_details(self):
        with self.assertLogs("kanbanapp.notfound", level="WARNING") as captured:
            resp = self.client.get(
                "/v1/models",
                HTTP_USER_AGENT="some-llm-client/1.0",
                HTTP_REFERER="http://example.local/chat",
            )
        self.assertEqual(resp.status_code, 404)
        joined = "\n".join(captured.output)
        self.assertIn("/v1/models", joined)
        self.assertIn("some-llm-client/1.0", joined)
        self.assertIn("http://example.local/chat", joined)
        self.assertIn("user=anon", joined)

    def test_normal_page_returns_200(self):
        self.client.force_login(User.objects.create_superuser(username="nlog", password="pass12345"))
        resp = self.client.get(reverse("dashboard"))
        self.assertEqual(resp.status_code, 200)


@override_settings(AUTH_PASSWORD_VALIDATORS=[])
class JiraLinkStatusAndMismatchTests(TestCase):
    """Jira linki, ayrı Jira statüsü ve pano/Jira uyuşmazlık rozeti."""

    def setUp(self):
        self.admin = User.objects.create_superuser(username="jira_admin", password="pass12345")
        self.client = Client()
        self.client.force_login(self.admin)
        self.conn = JiraConnection.objects.create(
            name="Test Jira", host="https://jira.example.local", username="u", password="p",
            created_by=self.admin,
        )
        self.project = Project.objects.create(
            key="JLM", name="Jira Link Projesi", created_by=self.admin,
            jira_connection=self.conn, sync_jira_status=True,
        )
        self.col_todo = KanbanColumn.objects.create(project=self.project, name="Yapılacak", position=0, status_type="custom")
        self.col_doing = KanbanColumn.objects.create(project=self.project, name="Çalışılıyor", position=1, status_type="custom")
        self.col_done = KanbanColumn.objects.create(project=self.project, name="Çözülmüş", position=2, status_type="custom")

    def _card(self, key="JLM-1", column=None):
        return KanbanCard.objects.create(
            project=self.project, column=column or self.col_doing,
            title="İş", jira_key=key, is_extra=True,
        )

    # --- URL ---
    def test_issue_url_builds_browse_link(self):
        self.assertEqual(self.conn.issue_url("JLM-1"), "https://jira.example.local/browse/JLM-1")
        self.assertIsNone(self.conn.issue_url(""))
        self.assertIsNone(self.conn.issue_url(None))

        no_scheme = JiraConnection.objects.create(name="Bare", host="jira.local", username="u", password="p")
        self.assertEqual(no_scheme.issue_url("A-1"), "http://jira.local/browse/A-1")

        trailing = JiraConnection.objects.create(name="Slash", host="https://jira.local/", username="u", password="p")
        self.assertEqual(trailing.issue_url("A-1"), "https://jira.local/browse/A-1")

    def test_card_jira_url_none_without_key_or_connection(self):
        plain = KanbanCard.objects.create(project=self.project, column=self.col_todo, title="Bağımsız", is_extra=True)
        self.assertIsNone(plain.jira_url)
        self.assertEqual(plain.jira_status_name, "")
        self.assertFalse(plain.status_mismatch)

        no_conn_project = Project.objects.create(key="NC", name="Bağlantısız", created_by=self.admin)
        no_conn_col = KanbanColumn.objects.create(project=no_conn_project, name="To Do", position=0, status_type="custom")
        no_conn_card = KanbanCard.objects.create(
            project=no_conn_project, column=no_conn_col, title="X", jira_key="NC-1", is_extra=True
        )
        self.assertIsNone(no_conn_card.jira_url)

    def test_issue_url_rejects_fake_subtask_keys(self):
        """Alt görev anahtarları (KEY-sub1) Jira'da link üretilmesin."""
        self.assertIsNone(self.conn.issue_url("EBELGE-80-sub1"))
        self.assertIsNone(self.conn.issue_url("not a key"))
        self.assertIsNone(self.conn.issue_url("  "))

        sub = KanbanCard.objects.create(
            project=self.project, column=self.col_doing, title="Alt görev",
            jira_key="EBELGE-80-sub1", is_extra=True,
        )
        self.assertIsNone(sub.jira_url)
        self.assertEqual(sub.jira_status_name, "")
        self.assertFalse(sub.status_mismatch)

    # --- is_closed ---
    def test_jira_issue_is_closed_three_ways(self):
        by_cat = JiraIssue.objects.create(
            project=self.project, jira_id="1", jira_key="JLM-1",
            status_key="In Progress", status_category="done",
        )
        self.assertTrue(by_cat.is_closed)

        by_res = JiraIssue.objects.create(
            project=self.project, jira_id="2", jira_key="JLM-2",
            status_key="Open", resolution="Fixed",
        )
        self.assertTrue(by_res.is_closed)

        by_name = JiraIssue.objects.create(
            project=self.project, jira_id="3", jira_key="JLM-3",
            status_key="Çözülmüş",
        )
        self.assertTrue(by_name.is_closed)

        open_issue = JiraIssue.objects.create(
            project=self.project, jira_id="4", jira_key="JLM-4",
            status_key="In Progress", status_category="indeterminate",
        )
        self.assertFalse(open_issue.is_closed)

    # --- kart yardımcıları + rozet ---
    def test_card_status_mismatch_only_when_jira_closed_and_board_active(self):
        JiraIssue.objects.create(
            project=self.project, jira_id="11", jira_key="JLM-1",
            status_key="Closed", status_category="done",
        )
        active_card = self._card("JLM-1", self.col_doing)
        self.assertEqual(active_card.jira_status_name, "Closed")
        self.assertTrue(active_card.jira_closed)
        self.assertTrue(active_card.status_mismatch)
        self.assertEqual(active_card.jira_url, "https://jira.example.local/browse/JLM-1")

        done_card = self._card("JLM-1", self.col_done)
        self.assertFalse(done_card.status_mismatch)

        no_issue_card = self._card("JLM-99", self.col_doing)
        self.assertEqual(no_issue_card.jira_status_name, "")
        self.assertFalse(no_issue_card.status_mismatch)

    def test_board_renders_jira_link_status_and_mismatch_banner(self):
        JiraIssue.objects.create(
            project=self.project, jira_id="11", jira_key="JLM-1",
            status_key="Closed", status_category="done",
        )
        self._card("JLM-1", self.col_doing)

        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()

        # Link
        self.assertIn('href="https://jira.example.local/browse/JLM-1"', html)
        self.assertIn("JLM-1 ↗", html)
        # Ayrı Jira statüsü rozeti
        self.assertIn("Jira: Closed", html)
        # Uyuşmazlık rozeti + pano üstü banner
        self.assertIn("⚠️ Jira kapalı", html)
        self.assertIn("Jira ile pano uyuşmuyor", html)
        self.assertEqual(len(resp.context["mismatch_cards"]), 1)

    def test_board_has_no_mismatch_banner_when_board_follows_jira(self):
        JiraIssue.objects.create(
            project=self.project, jira_id="11", jira_key="JLM-1",
            status_key="Closed", status_category="done",
        )
        self._card("JLM-1", self.col_done)

        resp = self.client.get(reverse("board", kwargs={"project_id": self.project.id}))
        self.assertNotContains(resp, "Jira ile pano uyuşmuyor")
        self.assertEqual(resp.context["mismatch_cards"], [])

    def test_sprint_board_and_report_show_jira_status(self):
        JiraIssue.objects.create(
            project=self.project, jira_id="11", jira_key="JLM-1",
            status_key="In Progress", status_category="indeterminate",
        )
        card = self._card("JLM-1", self.col_doing)
        sprint = Sprint.objects.create(project=self.project, name="JLM Sprint", status=Sprint.STATUS_ACTIVE)
        card.sprint = sprint
        card.save()

        board = self.client.get(reverse("sprint_board", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(board.status_code, 200)
        self.assertContains(board, "Jira: In Progress")
        self.assertIn(f'href="https://jira.example.local/browse/JLM-1"', board.content.decode())

        report = self.client.get(reverse("sprint_report", kwargs={"project_id": self.project.id, "sprint_id": sprint.id}))
        self.assertEqual(report.status_code, 200)
        self.assertContains(report, "Jira: In Progress")

    def test_card_detail_shows_jira_link_and_status(self):
        JiraIssue.objects.create(
            project=self.project, jira_id="11", jira_key="JLM-1",
            status_key="In Progress", status_category="indeterminate",
        )
        card = self._card("JLM-1", self.col_doing)
        resp = self.client.get(reverse("kanban_card_edit", kwargs={"project_id": self.project.id, "card_id": card.id}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "https://jira.example.local/browse/JLM-1")
        self.assertContains(resp, "Jira: In Progress")

    def test_refresh_stores_status_category_and_resolution_without_touching_column(self):
        from unittest.mock import patch

        card = self._card("JLM-1", self.col_doing)
        mock_pull = [{
            "id": "11", "key": "JLM-1", "summary": "Başlık", "description": "Açıklama",
            "status_id": 5, "status_key": "Closed", "status_category": "done", "resolution": "Fixed",
            "assignee": None, "reporter": None, "created": "", "updated": "2026-11-05T10:00:00",
            "sprint": None, "epic_key": None, "blocks": [], "blocked_by": [],
        }]
        with patch("kanbanapp.views.JiraService.pull_project_issues", return_value=mock_pull), \
             patch("kanbanapp.views.JiraService.sync_statuses", return_value=1):
            resp = self.client.post(reverse("refresh_project", kwargs={"project_id": self.project.id}), follow=True)
            self.assertEqual(resp.status_code, 200)

        issue = JiraIssue.objects.get(project=self.project, jira_key="JLM-1")
        self.assertEqual(issue.status_category, "done")
        self.assertEqual(issue.resolution, "Fixed")
        self.assertTrue(issue.is_closed)

        card.refresh_from_db()
        # Pano kolonu ezilmez
        self.assertEqual(card.column_id, self.col_doing.id)
        # Uyuşmazlık rozeti artık yanmalı
        self.assertTrue(card.status_mismatch)




















class JiraUserLookupTests(TestCase):
    """Kullanıcı ekleme ekranı: Jira kullanıcı kodundan bilgi çekme (admin, JSON)."""

    def setUp(self):
        self.admin_role = Role.objects.create(name="Admin", slug="admin", level=Role.LEVEL_ADMIN)
        self.prog_role = Role.objects.create(name="Programcı", slug="prog", level=Role.LEVEL_PROGRAMMER)
        self.admin = User.objects.create_user(username="ula", password="p", email="ula@t.local", role=self.admin_role)
        self.programmer = User.objects.create_user(username="ulp", password="p", email="ulp@t.local", role=self.prog_role)
        self.client = Client()
        self.conn = JiraConnection.objects.create(
            name="Lookup Jira", host="https://jira.lookup.local", username="svc", password="s3cret",
            created_by=self.admin,
        )
        self.url = reverse("jira_user_lookup")

    JIRA_INFO = {
        "username": "ahmet.yildiz",
        "display_name": "Ahmet Yıldız",
        "first_name": "Ahmet",
        "last_name": "Yıldız",
        "email": "ahmet.yildiz@example.com",
        "active": True,
    }

    # --- uç nokta ---
    def test_admin_lookup_returns_jira_info(self):
        from unittest.mock import patch
        self.client.force_login(self.admin)
        with patch("kanbanapp.views.JiraService.lookup_user", return_value=dict(self.JIRA_INFO)) as m:
            resp = self.client.post(self.url, {"username": "ahmet.yildiz"})
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.content)
        self.assertTrue(data["ok"])
        self.assertTrue(data["found"])
        self.assertEqual(data["username"], "ahmet.yildiz")
        self.assertEqual(data["first_name"], "Ahmet")
        self.assertEqual(data["last_name"], "Yıldız")
        self.assertEqual(data["email"], "ahmet.yildiz@example.com")
        self.assertFalse(data["username_taken"])
        self.assertFalse(data["email_taken"])
        self.assertEqual(data["connection"], "Lookup Jira")
        m.assert_called_once_with(self.conn, "ahmet.yildiz")

    def test_lookup_marks_existing_username_and_email(self):
        from unittest.mock import patch
        User.objects.create_user(username="ahmet.yildiz", password="p", email="taken@e.com")
        self.client.force_login(self.admin)
        info = dict(self.JIRA_INFO, email="taken@e.com")
        with patch("kanbanapp.views.JiraService.lookup_user", return_value=info):
            resp = self.client.post(self.url, {"username": "ahmet.yildiz"})
        data = json.loads(resp.content)
        self.assertTrue(data["ok"])
        self.assertTrue(data["username_taken"])
        self.assertTrue(data["email_taken"])

    def test_lookup_prefers_default_connection(self):
        from unittest.mock import patch
        other = JiraConnection.objects.create(
            name="Default Jira", host="https://jira.def.local", username="s", password="p", is_default=True,
            created_by=self.admin,
        )
        self.client.force_login(self.admin)
        with patch("kanbanapp.views.JiraService.lookup_user", return_value=dict(self.JIRA_INFO)) as m:
            self.client.post(self.url, {"username": "x"})
        self.assertEqual(m.call_args[0][0].id, other.id)

    def test_lookup_specific_connection_respected(self):
        from unittest.mock import patch
        other = JiraConnection.objects.create(name="Other", host="https://jira.o.local", username="s", password="p", created_by=self.admin)
        self.client.force_login(self.admin)
        with patch("kanbanapp.views.JiraService.lookup_user", return_value=dict(self.JIRA_INFO)) as m:
            self.client.post(self.url, {"username": "x", "connection": str(other.id)})
        self.assertEqual(m.call_args[0][0].id, other.id)

    def test_lookup_not_found_returns_friendly_error(self):
        from unittest.mock import patch
        self.client.force_login(self.admin)
        with patch(
            "kanbanapp.views.JiraService.lookup_user",
            side_effect=LookupError("'yok.biri' kodlu kullanıcı Jira dizininde bulunamadı."),
        ):
            resp = self.client.post(self.url, {"username": "yok.biri"})
        data = json.loads(resp.content)
        self.assertFalse(data["ok"])
        self.assertIn("bulunamadı", data["error"])

    def test_lookup_connection_failure_reported(self):
        from unittest.mock import patch
        self.client.force_login(self.admin)
        with patch(
            "kanbanapp.views.JiraService.lookup_user",
            side_effect=ConnectionError("Jira bağlantısı başarısız (https://jira.lookup.local): zincir"),
        ):
            resp = self.client.post(self.url, {"username": "x"})
        data = json.loads(resp.content)
        self.assertFalse(data["ok"])
        self.assertIn("bağlantısı başarısız", data["error"])

    def test_lookup_requires_admin(self):
        from unittest.mock import patch
        self.client.force_login(self.programmer)
        with patch("kanbanapp.views.JiraService.lookup_user") as m:
            resp = self.client.post(self.url, {"username": "x"}, follow=True)
        m.assert_not_called()
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn('"ok"', resp.content.decode("utf-8", errors="ignore"))

    def test_lookup_rejects_get(self):
        self.client.force_login(self.admin)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    def test_lookup_empty_code(self):
        self.client.force_login(self.admin)
        resp = self.client.post(self.url, {"username": "   "})
        data = json.loads(resp.content)
        self.assertFalse(data["ok"])
        self.assertIn("boş", data["error"])

    def test_lookup_without_any_connection(self):
        self.client.force_login(self.admin)
        JiraConnection.objects.all().delete()
        resp = self.client.post(self.url, {"username": "x"})
        data = json.loads(resp.content)
        self.assertFalse(data["ok"])
        self.assertIn("Jira bağlantısı yok", data["error"])

    def test_register_page_shows_lookup_box_and_manual_fields(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("register"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "jira-lookup-btn")
        self.assertContains(resp, "jira-user-code")
        # Bağımsız (yerel) kullanıcı girişi için elle doldurma alanları duruyor
        self.assertContains(resp, 'name="username"')
        self.assertContains(resp, 'name="email"')
        self.assertContains(resp, 'name="password1"')


class JiraClientUserParsingTests(TestCase):
    """JiraClient.get_user ve parse_jira_user birim testleri (ağ yok)."""

    def setUp(self):
        self.conn = JiraConnection.objects.create(
            name="C", host="https://jira.c.local", username="svc", password="p"
        )

    def _client(self, fake_jira):
        from .services import JiraClient
        client = JiraClient(self.conn)
        client._jira = fake_jira
        return client

    def test_parse_jira_user_splits_multiword_surname(self):
        from types import SimpleNamespace
        from .services import parse_jira_user
        user = SimpleNamespace(
            name="a.yildiz", key="a.yildiz", displayName="Ahmet Yıldız Baş",
            emailAddress="a@e.com ", active=True,
        )
        info = parse_jira_user(user)
        self.assertEqual(info["username"], "a.yildiz")
        self.assertEqual(info["first_name"], "Ahmet")
        self.assertEqual(info["last_name"], "Yıldız Baş")
        self.assertEqual(info["email"], "a@e.com")
        self.assertTrue(info["active"])

    def test_parse_jira_user_missing_email_and_single_word(self):
        from types import SimpleNamespace
        from .services import parse_jira_user
        info = parse_jira_user(SimpleNamespace(name="ops", displayName="Ops", active=False))
        self.assertEqual(info["email"], "")
        self.assertEqual(info["first_name"], "Ops")
        self.assertEqual(info["last_name"], "")
        self.assertFalse(info["active"])

    def test_get_user_uses_user_endpoint_first(self):
        from types import SimpleNamespace

        calls = {"user": [], "search": []}

        class FakeJira:
            def user(self, username):
                calls["user"].append(username)
                return SimpleNamespace(
                    name=username, displayName="Ali Veli",
                    emailAddress="ali@e.com", active=True,
                )

            def search_users(self, **kwargs):
                calls["search"].append(kwargs)
                return []

        info = self._client(FakeJira()).get_user("ali")
        self.assertEqual(info["username"], "ali")
        self.assertEqual(info["first_name"], "Ali")
        self.assertEqual(calls["user"], ["ali"])
        self.assertEqual(calls["search"], [])  # ilk deneme başarılıysa arama yapılmaz

    def test_get_user_falls_back_to_search_exact_match(self):
        from types import SimpleNamespace

        class FakeJira:
            def user(self, username):
                raise Exception("404 User not found")

            def search_users(self, **kwargs):
                return [
                    SimpleNamespace(name="ali.can", displayName="Ali Can", emailAddress="", active=True),
                    SimpleNamespace(name="ali", displayName="Ali Veli", emailAddress="a@e.com", active=True),
                ]

        info = self._client(FakeJira()).get_user("ali")
        self.assertEqual(info["display_name"], "Ali Veli")

    def test_get_user_not_found_raises_lookup_error(self):
        class FakeJira:
            def user(self, username):
                raise Exception("404 User not found")

            def search_users(self, **kwargs):
                return []

        with self.assertRaises(LookupError):
            self._client(FakeJira()).get_user("yok")

    def test_get_user_search_failure_raises_connection_error(self):
        class FakeJira:
            def user(self, username):
                raise Exception("404 User not found")

            def search_users(self, **kwargs):
                raise Exception("Connection refused")

        with self.assertRaises(ConnectionError):
            self._client(FakeJira()).get_user("x")

    def test_get_user_empty_code(self):
        from .services import JiraClient
        client = JiraClient(self.conn)
        with self.assertRaises(ValueError):
            client.get_user("   ")
