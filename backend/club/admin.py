import shutil
from datetime import datetime, timedelta

from django import forms
from django.conf import settings
from django.apps import apps
from django.contrib import admin, messages
from django.contrib.admin.widgets import FilteredSelectMultiple
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import AdminPasswordChangeForm, UserCreationForm
from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.template.response import TemplateResponse
from django.urls import path
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.html import format_html
from django.utils.http import urlencode

from . import bankimport, ledger
from .models import Announcement, ClubSetting, Comment, Event, Member, Post, Registration, SharedAccount, Transaction

# 화면 색·문구 틀은 backend/templates/admin/ 에서 바꾼다. 여기서는 이름과 메뉴만.
admin.site.site_header = admin.site.site_title = "Mythos 관리"
admin.site.site_url = "/staff"  # 왼쪽 위 [‹ 운영 화면]이 돌아가는 곳: 회원 앱 운영 탭 (관리자 화면 바로가기가 모인 곳)
admin.site.index_title = "관리 메뉴"
# 운영진이 보는 이름. Meta가 아니라 실행 중 값만 바꾸므로 django.contrib.auth에 마이그레이션이 생기지 않는다.
User._meta.verbose_name = User._meta.verbose_name_plural = "회원 계정"
apps.get_app_config("auth").verbose_name = "동아리"

MENU = ["User", "Member", "Event", "Transaction", "Announcement", "Post", "SharedAccount", "ClubSetting"]


def get_app_list(request, app_label=None):
    """첫 화면·옆 메뉴: 회원 계정까지 '동아리' 한 묶음에, 자주 쓰는 순서로."""
    groups = admin.AdminSite.get_app_list(admin.site, request, app_label)
    club = next((g for g in groups if g["app_label"] == "club"), None)
    if app_label or not club:
        return groups
    models = [m for g in groups for m in g["models"]]
    models.sort(key=lambda m: MENU.index(m["object_name"]) if m["object_name"] in MENU else len(MENU))
    return [{**club, "models": models}]


admin.site.get_app_list = get_app_list


def unchecked_attendance():
    """확정 신청 중 출석을 아직 체크하지 않은 신청 수 (이미 시작한 모임만). 모임 목록 '출석 체크' 칸과 첫 화면이 같이 쓴다."""
    return Count("registrations", filter=Q(registrations__status=Registration.Status.CONFIRMED,
                                           registrations__attendance=Registration.Attendance.UNKNOWN))


def index(request, extra_context=None):
    """첫 화면 '자주 하는 일'에 승인 대기 회원 수와 출석 체크가 남은 모임 수를 보여 준다 (templates/admin/index.html)."""
    pending = Member.objects.filter(status=Member.Status.PENDING).count()
    unchecked = (Event.objects.filter(starts_at__lte=timezone.now()).annotate(unchecked=unchecked_attendance())
                 .filter(unchecked__gt=0).count())
    context = {"pending_signups": pending, "unchecked_events": unchecked, **(extra_context or {})}
    return admin.AdminSite.index(admin.site, request, context)


admin.site.index = index


def disk_view(request):
    """서버 디스크 (관리 홈 카드, 회원 앱 운영 탭에서 연다). 남은 용량과 이 앱이 쓰는 파일(DB, 백업)을 보인다.
    data 폴더가 서버 디스크에 연결돼 있어(docker-compose.yml) 그 디스크 전체 용량이 보인다.
    올린 통장 CSV는 메모리에서 읽고 버려 저장하지 않으므로 목록이 없다."""
    data_dir = settings.DB_PATH.parent
    usage = shutil.disk_usage(data_dir)
    size = lambda p: p.stat().st_size if p.exists() else 0
    db = settings.DB_PATH
    db_size = sum(size(db.with_name(db.name + ext)) for ext in ("", "-wal", "-shm"))
    backups = sorted((data_dir / "backups").glob("*.sqlite3"), reverse=True) if (data_dir / "backups").is_dir() else []
    backups = [{"name": b.name, "size": size(b), "when": datetime.fromtimestamp(b.stat().st_mtime)} for b in backups]
    context = {**admin.site.each_context(request), "title": "서버 디스크",
               "total": usage.total, "used": usage.used, "free": usage.free,
               "used_pct": round(usage.used * 100 / usage.total) if usage.total else 0,
               "low": usage.free < usage.total * 0.1, "db_size": db_size,
               "backups": backups, "backups_size": sum(b["size"] for b in backups)}
    return TemplateResponse(request, "admin/disk.html", context)


_site_urls = admin.site.get_urls
admin.site.get_urls = lambda: [path("disk/", admin.site.admin_view(disk_view), name="disk")] + _site_urls()


def login(request, extra_context=None):
    """관리자 화면 로그인도 회원 앱 로그인 화면으로 보낸다. 실패 횟수 제한(api.login_view)을 거치지 않는 입구를 남기지 않는다.
    로그인 상태는 회원 앱과 같이 쓰므로, 앱에서 로그인하면 next의 관리자 화면으로 돌아온다 (Login.vue)."""
    return redirect(f"/login?{urlencode({'next': request.GET.get('next', reverse('admin:index'))})}")


admin.site.login = login


def won(amount):
    return f"{amount:,}원"


def help_texts(**texts):
    """모델 help_text를 관리자 화면에서만 바꾼다 (모델을 고치면 마이그레이션이 생긴다)."""
    return type("HelpTextForm", (forms.ModelForm,), {"Meta": type("Meta", (), {"help_texts": texts})})


def simplify_password_fields(form):
    """'비밀번호 기반 인증' 선택(SSO·LDAP용)을 빼고, 비밀번호 칸 두 개와 짧은 안내만 남긴다."""
    form.fields.pop("usable_password", None)
    p1, p2 = form.fields["password1"], form.fields["password2"]
    p1.required = p2.required = True
    p1.help_text = ("8자 이상으로, 영문·숫자·특수문자를 모두 넣어 주세요. 특수문자로 시작할 수 없고, "
                    "흔한 것이나 아이디와 비슷한 것도 쓸 수 없어요.")
    p2.help_text = "한 번 더 입력해 주세요."


class AddUserForm(UserCreationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        simplify_password_fields(self)


class ResetPasswordForm(AdminPasswordChangeForm):
    """운영진이 관리자 화면에서 비밀번호를 바꾸면 회원은 다음 로그인 때 새로 정해야 한다."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        simplify_password_fields(self)

    def save(self, commit=True):
        user = super().save(commit)
        Member.objects.filter(user=user).update(must_change_password=True)
        return user


def apply_status_change(form):
    """회원·회원 계정 화면에서 상태를 바꿔 저장한 뒤 호출한다. 승인 대기 → 활동이면 가입일을 승인한 날로
    (회원 목록의 '가입 승인' 액션도 같은 규칙: MemberAdmin.approve_signups),
    휴면·탈퇴로 바뀌면 시작 전 모임 신청을 취소한다."""
    member = form.instance
    if "status" not in form.changed_data:
        return
    if member.status == Member.Status.ACTIVE and form.initial.get("status") == Member.Status.PENDING:
        member.joined_on = timezone.localdate()
        member.save(update_fields=["joined_on"])
    elif member.status != Member.Status.ACTIVE:
        member.cancel_upcoming()


MemberForm = help_texts(must_change_password="켜 두면 다음 로그인 때 새 비밀번호를 정하게 해요.")


class MemberInline(admin.StackedInline):
    model = Member
    form = MemberForm
    can_delete = False
    verbose_name = verbose_name_plural = "회원 정보"


admin.site.unregister(User)
admin.site.unregister(Group)  # 권한은 '운영진' 체크 하나로 충분하다.


@admin.register(User)
class ClubUserAdmin(UserAdmin):
    inlines = [MemberInline]
    add_form = AddUserForm
    change_password_form = ResetPasswordForm
    list_display = ["login_id", "name", "email", "member_status", "operator", "can_login"]
    list_select_related = ["member"]  # 이름·상태 칸이 줄마다 회원을 따로 읽지 않게
    list_filter = ["member__status"]
    show_facets = admin.ShowFacets.NEVER  # 필터 옆 '개수 표시' 버튼을 숨긴다
    search_fields = ["username", "member__name", "email"]
    add_fieldsets = [(None, {"fields": ["username", "email", "password1", "password2"]})]
    fieldsets = [
        (None, {"fields": ["username", "email", "password_reset"]}),
        ("권한", {"fields": ["is_active", "is_staff"]}),
        ("기록", {"fields": ["last_login", "date_joined"]}),
    ]
    readonly_fields = ["password_reset", "last_login", "date_joined"]
    LABELS = {
        "username": ("아이디", "글자, 숫자와 @ . + - _ 만 쓸 수 있어요."),
        "email": ("이메일", "운영진이 만드는 계정은 비워도 돼요."),
        "is_active": ("로그인 허용", "끄면 이 아이디로 로그인할 수 없어요. 계정을 지우는 대신 이 칸을 꺼 주세요."),
        "is_staff": ("운영진", "체크하면 관리자 화면과 운영 대시보드를 모두 쓸 수 있어요."),
    }

    @admin.display(description="아이디", ordering="username")
    def login_id(self, obj):
        return obj.username

    @admin.display(description="이름", ordering="member__name")
    def name(self, obj):
        member = Member.of(obj)
        return member and member.name

    @admin.display(boolean=True, description="로그인 허용", ordering="is_active")
    def can_login(self, obj):
        return obj.is_active

    @admin.display(description="비밀번호")
    def password_reset(self, obj):
        return format_html(
            '<a class="button" href="{}">비밀번호 초기화</a>'
            '<br><span class="mini quiet">회원은 다음 로그인 때 비밀번호를 다시 정해요.</span>',
            reverse("admin:auth_user_password_change", args=[obj.pk]))

    @admin.display(description="상태", ordering="member__status")
    def member_status(self, obj):
        member = Member.of(obj)
        return member and member.get_status_display()

    @admin.display(boolean=True, description="운영진", ordering="is_staff")
    def operator(self, obj):
        return obj.is_staff

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        if db_field.name in self.LABELS:
            kwargs["label"], kwargs["help_text"] = self.LABELS[db_field.name]
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        obj.is_superuser = obj.is_staff  # 운영진 = 모든 권한
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        super().save_formset(request, form, formset, change)
        for f in formset.forms:
            apply_status_change(f)

    def get_deleted_objects(self, objs, request):
        """계정을 지울 때 '지울 수 없음' 안내에 그 계정의 글·댓글 제목이 나오면 익명 글의 작성자가 드러난다.
        익명 글 작성자를 볼 수 없는 운영진에게는 글·댓글을 개수로만 보인다."""
        deleted, counts, perms, protected = super().get_deleted_objects(objs, request)
        if not sees_anonymous_authors(request.user):
            hidden = {}
            kept = []
            for item in protected:
                label = next((m._meta.verbose_name for m in (Post, Comment) if str(item).startswith(f"{m._meta.verbose_name}:")), None)
                if label:
                    hidden[label] = hidden.get(label, 0) + 1
                else:
                    kept.append(item)
            protected = kept + [f"{label} {n}개" for label, n in hidden.items()]
        return deleted, counts, perms, protected


@admin.register(Member)
class MemberAdmin(admin.ModelAdmin):
    form = MemberForm
    list_display = ["name", "status", "user", "email", "phone", "joined_on"]  # 상태(승인)를 이름 옆에: 휴대폰에서 옆으로 밀지 않게
    list_editable = ["status"]  # 목록에서 바로 바꾸고 '저장'. 승인 대기 → 활동이면 가입일이 오늘로 (save_model)
    list_select_related = ["user"]
    search_fields = ["name", "user__username", "user__email", "phone"]
    actions = ["approve_signups"]

    @admin.display(description="이메일", ordering="user__email")
    def email(self, obj):
        return obj.user.email

    @admin.action(description="가입 승인")
    def approve_signups(self, request, queryset):
        """고른 회원 중 승인 대기만 활동으로. 가입일은 승인한 날(회비는 그 달부터)."""
        count = queryset.filter(status=Member.Status.PENDING).update(
            status=Member.Status.ACTIVE, joined_on=timezone.localdate())
        if count:
            self.message_user(request, f"{count}명을 승인했어요. 이제 로그인할 수 있어요.")
        else:
            self.message_user(request, "고른 회원 중 승인 대기인 회원이 없어요.", messages.WARNING)

    def has_add_permission(self, request):
        return False  # 회원은 회원 계정 추가 화면에서 아이디와 함께 만든다 (templates/admin/club/member/change_list.html)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        apply_status_change(form)


class WrappedFilteredSelectMultiple(FilteredSelectMultiple):
    """SelectFilter2.js가 위젯을 부모 맨 앞에 넣으므로, Django가 하듯 div로 감싸야 라벨 뒤에 그려진다."""

    def render(self, *args, **kwargs):
        return format_html('<div class="related-widget-wrapper">{}</div>', super().render(*args, **kwargs))


class SharedAccountForm(forms.ModelForm):
    members = forms.ModelMultipleChoiceField(
        Member.objects.select_related("shared_account"), required=False, label="쓰는 회원",
        widget=WrappedFilteredSelectMultiple("회원", False),
        help_text="회원 한 명은 공유 계정 하나에만 속해요. 다른 계정에 있던 회원을 고르면 이 계정으로 옮겨져요.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["members"].initial = self.instance.members.all()
        # 다른 계정에 속한 회원은 그 계정을 붙여 보여 준다: "박민수 (club.team2@gmail.com)"
        self.fields["members"].label_from_instance = lambda m: (
            f"{m.name} ({m.shared_account.email})" if m.shared_account_id not in (None, self.instance.pk) else m.name)


@admin.register(SharedAccount)
class SharedAccountAdmin(admin.ModelAdmin):
    form = SharedAccountForm
    list_display = ["email", "memo", "member_names"]
    search_fields = ["email", "memo"]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("members")  # '쓰는 회원' 칸

    @admin.display(description="쓰는 회원")
    def member_names(self, obj):
        return ", ".join(m.name for m in obj.members.all())

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # 고른 회원은 이 계정으로(다른 계정에서 옮겨 옴), 선택에서 뺀 회원은 계정 없음으로.
        form.instance.members.set(form.cleaned_data["members"])


class DateHourMinuteWidget(forms.MultiWidget):
    """날짜(달력) + 시(0~23시) + 분(5분 단위). Django 기본 시계는 '지금·자정·오전 6시·정오·오후 6시'만 골라진다.
    세 칸을 'YYYY-MM-DD HH:MM' 한 줄로 합쳐 forms.DateTimeField가 그대로 읽는다.
    좁은 화면에서 Django가 폼 칸을 세로로 쌓으므로 div.hm-row로 감싸 늘 한 줄에 둔다 (templates/admin/base_site.html)."""

    def __init__(self):
        blank = [("", "--")]
        super().__init__([
            forms.DateInput(attrs={"type": "date", "aria-label": "날짜"}, format="%Y-%m-%d"),
            forms.Select(attrs={"aria-label": "시"}, choices=blank + [(f"{h:02d}", f"{h}시") for h in range(24)]),
            forms.Select(attrs={"aria-label": "분"}, choices=blank + [(f"{m:02d}", f"{m:02d}분") for m in range(0, 60, 5)]),
        ])

    def render(self, *args, **kwargs):
        return format_html('<div class="hm-row">{}</div>', super().render(*args, **kwargs))

    def decompress(self, value):
        if isinstance(value, str):  # 오류로 다시 그릴 때는 value_from_datadict가 합친 "날짜 시:분" (일부가 빌 수 있음)
            day, _, hour_minute = value.partition(" ")
            hour, _, minute = hour_minute.partition(":")
            return [day or None, hour, minute]
        if not value:
            return [None, "", ""]
        if timezone.is_aware(value):
            value = timezone.localtime(value)
        minute = f"{value.minute:02d}"
        if minute not in dict(self.widgets[2].choices):  # 5분 단위가 아닌 예전 값도 그대로 보이게
            self.widgets[2].choices = [*self.widgets[2].choices, (minute, f"{minute}분")]
        return [value.date(), f"{value.hour:02d}", minute]

    def value_from_datadict(self, data, files, name):
        """'날짜 시:분'으로 합친다. 셋 다 비면 "" (필수 오류). 일부만 고르면 DateTimeField가 형식 오류로 돌려보내고,
        decompress가 이 문자열을 다시 나눠 오류 화면에 고른 값을 남긴다."""
        values = super().value_from_datadict(data, files, name)
        return "{} {}:{}".format(*values) if any(values) else ""


class EventForm(help_texts(capacity="넘게 신청해도 받아요. 목록에 넘친 인원이 빨갛게 보여요. 0이면 정원이 없어요.")):
    starts_at = forms.DateTimeField(label="일시", widget=DateHourMinuteWidget(), error_messages={
        "required": "날짜, 시, 분을 모두 골라 주세요.", "invalid": "날짜, 시, 분을 모두 골라 주세요."})


class RegistrationInline(admin.TabularInline):
    model = Registration
    extra = 0
    fields = ["member", "status", "attendance", "applied"]
    readonly_fields = ["applied"]
    autocomplete_fields = ["member"]
    radio_fields = {"attendance": admin.HORIZONTAL}  # 드롭다운을 열지 않고 한 번에 누른다

    @admin.display(description="신청 시각")
    def applied(self, obj):
        """'11/30 21:22'. 긴 날짜가 휴대폰에서 줄을 여러 줄로 늘리지 않게 짧게."""
        return f"{timezone.localtime(obj.applied_at):%m/%d %H:%M}" if obj.pk else "-"


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    form = EventForm
    list_display = ["title", "starts_at", "place", "capacity_text", "attendance_check"]
    search_fields = ["title"]
    date_hierarchy = "starts_at"
    inlines = [RegistrationInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            applied=Count("registrations", filter=Q(registrations__status=Registration.Status.CONFIRMED)),
            unchecked=unchecked_attendance())

    @admin.display(description="출석 체크")
    def attendance_check(self, obj):
        if obj.starts_at > timezone.now():
            return "모임 전"
        if obj.unchecked:
            return format_html('<span style="color: var(--error-fg); font-weight: 600">{}명 남음</span>', obj.unchecked)
        return "완료"

    @admin.display(description="신청 / 정원", ordering="applied")
    def capacity_text(self, obj):
        """API 계약의 화면 표기: 23 / 20명 (넘치면 빨갛게 + (+3명)), 정원 0이면 23명 · 정원 없음."""
        if not obj.capacity:
            return f"{obj.applied}명 · 정원 없음"
        text = f"{obj.applied} / {obj.capacity}명"
        if obj.applied <= obj.capacity:
            return text
        return format_html('<span style="color: var(--error-fg)">{} (+{}명)</span>', text, obj.applied - obj.capacity)


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    form = help_texts(
        category="회비는 회원과 회비 대상 월을 꼭 넣어요. 장소 대여와 기타 지출은 어느 모임에 쓴 돈인지 골라 둘 수 있어요.",
        amount="원 단위 숫자만 써요. 들어온 돈인지 나간 돈인지는 구분으로 정해져요.",
        dues_month="회비일 때만 써요. 예: 2026-11. 여러 달을 한 번에 냈으면 달마다 한 줄씩 넣어요.",
    )
    list_display = ["date", "category", "amount_text", "member", "dues_month", "memo", "event", "creator"]  # 휴대폰에서 모임·입력자는 숨긴다 (base_site.html)
    list_select_related = ["member", "event", "created_by__member"]  # 입력자 칸까지 한 번에
    list_filter = ["category", "date"]
    show_facets = admin.ShowFacets.NEVER
    date_hierarchy = "date"
    search_fields = ["memo", "member__name"]
    autocomplete_fields = ["member", "event"]
    readonly_fields = ["created_by"]
    radio_fields = {"category": admin.HORIZONTAL}
    # 구분에 맞는 칸만 보이고, 회비를 고르면 금액에 월 회비를 채운다 (templates/admin/club/transaction/change_form.html)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        # 브라우저 달력으로 고른다 (Django 기본은 글자 칸 + '오늘' 링크)
        if db_field.name == "date":
            kwargs["widget"] = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
        elif db_field.name == "dues_month":  # 'YYYY-MM' 그대로 주고받는다. 지원하지 않는 브라우저는 글자 칸
            kwargs["widget"] = forms.TextInput(attrs={"type": "month", "placeholder": "2026-11"})
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def get_changeform_initial_data(self, request):
        return {"dues_month": f"{timezone.localdate():%Y-%m}", **super().get_changeform_initial_data(request)}

    def get_fields(self, request, obj=None):
        fields = super().get_fields(request, obj)
        return fields if obj else [f for f in fields if f != "created_by"]  # 새로 넣을 때 '입력자: -'는 보이지 않게

    @staticmethod
    def dues_context():
        """장부 목록·입력 화면의 회원×월 회비 표 (대시보드와 같은 계산, templates/admin/club/transaction/dues_grid.html)."""
        # ClubSetting.get()은 행이 없으면 만들어서, 화면을 열기만 해도 운영 설정 추가가 막힌다. 읽기만 한다.
        dues = ClubSetting.objects.filter(pk=1).values_list("monthly_dues", flat=True).first() or 0
        grid = ledger.dues_grid(ledger.grid_members(), dues, ledger.dues_paid())
        grid["monthly_dues_text"] = won(dues)
        for r in grid["rows"]:  # 템플릿용 칸: paid(낸 달 ✓), before(가입 전 ·), open(체크해서 넣을 수 있는 칸)
            r["cells"] = []
            for mo, due, p in zip(grid["months"], r["due"], r["paid"]):
                kind = "paid" if p and not due else "before" if mo < r["joined"] else "open"
                label = ("일부" if p else "미납") if due else "입력"  # 월 회비가 없으면 미납을 판단하지 않는다
                r["cells"].append({"month": mo, "due": due or "", "paid_text": f"{p:,}", "kind": kind, "label": label})
        # 접었을 때 제목 옆에 보이는 미납 칸 수 (월 회비가 있어야 미납을 판단한다)
        grid["unpaid_cells"] = sum(1 for r in grid["rows"] for c in r["cells"] if c["kind"] == "open" and c["due"])
        return {"monthly_dues": dues, "dues_grid": grid}

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        return super().changeform_view(request, object_id, form_url, {**self.dues_context(), **(extra_context or {})})

    def changelist_view(self, request, extra_context=None):
        return super().changelist_view(request, {**self.dues_context(), **(extra_context or {})})

    def save_model(self, request, obj, form, change):
        if not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    @admin.display(description="금액", ordering="amount")
    def amount_text(self, obj):
        return won(obj.amount)

    # ---- 통장 내역 올리기: CSV 올리기 → 미리보기에서 고치기 → 한 번에 넣기 (club/bankimport.py) ----

    def get_urls(self):
        view = self.admin_site.admin_view(self.import_view)
        return [path("import/", view, name="club_transaction_import"), *super().get_urls()]

    def import_view(self, request):
        setting = ClubSetting.get()
        context = {**self.admin_site.each_context(request), "opts": self.model._meta, "title": "통장 내역 올리기",
                   "synced_until": setting.bank_synced_until, "sync_note": setting.bank_sync_note,
                   "next_from": setting.bank_synced_until and setting.bank_synced_until + timedelta(days=1),
                   "categories": Transaction.Category.choices,
                   "members": Member.objects.order_by("name")}
        if request.method == "POST" and "confirm" in request.POST:
            rows = self.posted_rows(request.POST)
            saved, errors = self.save_rows(request, rows)
            if not errors:
                skipped = len(rows) - saved
                msg = f"{saved}건을 장부에 넣었어요." + (f" {skipped}건은 건너뛰었어요." if skipped else "")
                until = parse_date(request.POST.get("statement_until", "") or "")
                setting = ClubSetting.get()
                if until and (setting.bank_synced_until is None or until > setting.bank_synced_until):
                    setting.bank_synced_until = until
                    setting.save(update_fields=["bank_synced_until"])
                    msg += f" 운영 설정의 '통장 맞춘 날'을 {until:%Y-%m-%d}로 적었어요."
                self.message_user(request, msg)
                return redirect("admin:club_transaction_changelist")
            statement = {k: request.POST.get(f"statement_{k}", "") for k in ("start", "end", "balance", "until")}
            return TemplateResponse(request, "admin/club/transaction/import.html",
                                    {**context, "rows": rows, "errors": errors, "statement": statement})
        if request.method == "POST":
            upload = request.FILES.get("file")
            if upload is None:
                return TemplateResponse(request, "admin/club/transaction/import.html", {**context, "upload_error": "파일을 골라 주세요."})
            if upload.size > 2 * 1024 * 1024:
                return TemplateResponse(request, "admin/club/transaction/import.html", {**context, "upload_error": "파일이 너무 커요 (2MB까지). 기간을 나눠서 받아 주세요."})
            try:
                text = bankimport.decode(upload.read())
                parsed = bankimport.read_rows(text)
            except bankimport.ImportError_ as e:
                return TemplateResponse(request, "admin/club/transaction/import.html", {**context, "upload_error": str(e)})
            first = min(parsed, key=lambda r: r["when"])
            last = max(parsed, key=lambda r: r["when"])
            statement = {"start": f"{first['when']:%Y-%m-%d}", "end": f"{last['when']:%Y-%m-%d}",
                         "balance": "" if last["balance"] is None else last["balance"],
                         "until": f"{bankimport.period_end(text) or last['when'].date():%Y-%m-%d}"}
            return TemplateResponse(request, "admin/club/transaction/import.html",
                                    {**context, "rows": bankimport.propose(parsed), "statement": statement})
        return TemplateResponse(request, "admin/club/transaction/import.html", context)

    @staticmethod
    def posted_rows(post):
        """미리보기에서 고친 값. 원래 값(거래일·금액·방향·표시)은 숨은 칸으로 다시 받는다."""
        rows = []
        for i in range(min(int(post.get("count", 0) or 0), 2000)):
            g = lambda k: post.get(f"{k}_{i}", "").strip()
            rows.append({"i": i, "ref": g("ref"), "date": g("date"), "time": g("time"), "amount": g("amount"),
                         "direction": g("direction"), "name": g("name"), "bank_memo": g("bank_memo"),
                         "include": post.get(f"include_{i}") == "on", "category": g("category"),
                         "member_id": int(g("member")) if g("member").isdigit() else "", "member_name": g("member_name"),
                         "dues_month": g("dues_month"),
                         "memo": g("memo"), "note": g("note"), "done": g("done") == "1"})
        return rows

    @staticmethod
    def save_rows(request, rows):
        """체크한 행을 한 번에 넣는다. 한 건이라도 안 되면 아무것도 넣지 않고 {행 번호: 오류}를 돌려준다."""
        errors, objs = {}, []
        for r in rows:
            if not r["include"] or r["done"]:
                continue
            income = r["direction"] == "입금"
            if not r["ref"].startswith("toss:") or len(r["ref"]) > 64 or not r["amount"].isdigit():
                errors[r["i"]] = "파일을 다시 올려 주세요."
                continue
            if r["category"] not in (Transaction.INCOME if income else Transaction.EXPENSES):
                errors[r["i"]] = f"{r['direction']}에는 {'회비나 기타 수입' if income else '장소 대여나 기타 지출'}만 고를 수 있어요."
                continue
            obj = Transaction(date=r["date"], category=r["category"], amount=int(r["amount"]), member_id=r["member_id"] or None,
                              dues_month=r["dues_month"], memo=r["memo"][:200], created_by=request.user, bank_ref=r["ref"])
            try:
                obj.full_clean()
            except ValidationError as e:
                msgs = e.message_dict
                if "__all__" in msgs and any("bank_ref" in m or "통장 내역" in m for m in msgs["__all__"]):
                    errors[r["i"]] = "이미 장부에 넣은 거래예요. 체크를 풀어 주세요."
                else:
                    labels = {f.name: f.verbose_name for f in Transaction._meta.fields}
                    errors[r["i"]] = " ".join(f"{labels.get(k, '')} {' '.join(v)}".strip() for k, v in msgs.items())
                continue
            objs.append(obj)
        if errors:
            return 0, errors
        try:
            with transaction.atomic():  # 그사이 다른 운영진이 같은 내역을 넣었으면 고유 제약에 걸려 모두 취소
                Transaction.objects.bulk_create(objs)
        except IntegrityError:
            return 0, {r["i"]: "그사이 다른 운영진이 넣었을 수 있어요. 파일을 다시 올려 주세요." for r in rows if r["include"]}
        return len(objs), {}

    @admin.display(description="입력자", ordering="created_by__member__name")
    def creator(self, obj):
        return obj.created_by and Member.name_of(obj.created_by)


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = ["title", "created_at"]
    search_fields = ["title", "body"]


def sees_anonymous_authors(user):
    """익명 글의 실제 작성자를 볼 수 있는 계정인지. .env의 ANONYMOUS_AUTHOR_VIEWERS(아이디)에 있는 계정만.
    운영진도 기본은 회원 앱처럼 '익명'으로 본다."""
    return user.username.lower() in {u.lower() for u in settings.ANONYMOUS_AUTHOR_VIEWERS}


def real_author(obj):
    """실제 작성자 '이름 (아이디)'. 볼 수 있는 계정에게만 보인다."""
    return f"{Member.name_of(obj.author)} ({obj.author.username})" if obj and obj.author_id else "-"


class CommentInline(admin.TabularInline):
    model = Comment
    extra = 0
    # 운영진은 지우기만 한다. 작성자 칸은 볼 수 있는 계정이면 실제 이름, 아니면 회원 앱과 같은 표시
    readonly_fields = ["author_real", "author_shown", "body", "created_at"]

    def get_fields(self, request, obj=None):
        return ["author_real" if sees_anonymous_authors(request.user) else "author_shown", "body", "created_at"]

    @admin.display(description="작성자")
    def author_real(self, obj):
        return real_author(obj)

    @admin.display(description="작성자")
    def author_shown(self, obj):
        if obj.post.anonymous and obj.author_id == obj.post.author_id:
            return "익명(글쓴이)"
        return Member.name_of(obj.author)

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_select_related = ["author__member"]
    search_fields = ["title", "body"]
    readonly_fields = ["author_real", "author_shown", "anonymous"]  # 익명 여부는 작성자가 쓸 때 정한다
    inlines = [CommentInline]

    # 익명 글의 실제 작성자는 ANONYMOUS_AUTHOR_VIEWERS 계정만 본다 (sees_anonymous_authors). 나머지 운영진은 '익명'.
    def get_list_display(self, request):
        author = "author_name" if sees_anonymous_authors(request.user) else "author_shown"
        return ["title", author, "created_at", "comment_count"]

    def get_fields(self, request, obj=None):
        return ["title", "body", "author_real" if sees_anonymous_authors(request.user) else "author_shown", "anonymous"]

    @admin.display(description="작성자")
    def author_real(self, obj):
        return real_author(obj)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.author = request.user
        super().save_model(request, obj, form, change)

    @admin.display(description="작성자", ordering="author__member__name")
    def author_name(self, obj):
        name = Member.name_of(obj.author)
        return f"{name} (익명)" if obj.anonymous else name

    @admin.display(description="작성자")  # 이름순 정렬을 두지 않는다: 정렬 위치로 익명 글 작성자를 짐작할 수 있다
    def author_shown(self, obj):
        if obj is None or not obj.author_id:  # 운영진이 새 글을 쓰는 화면
            return "-"
        return "익명" if obj.anonymous else Member.name_of(obj.author)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(comment_count=Count("comments"))

    @admin.display(description="댓글 수", ordering="comment_count")
    def comment_count(self, obj):
        return obj.comment_count


@admin.register(ClubSetting)
class ClubSettingAdmin(admin.ModelAdmin):
    form = help_texts(
        monthly_dues="한 명이 한 달에 내는 금액이에요. 원 단위로 써요.",
        carry_over="이 앱으로 장부를 옮기기 전에 남아 있던 돈이에요.",
        carry_over_date="이 날짜가 끝났을 때 잔액이 이월 잔액이에요. 다음 날부터의 거래만 더해요. 비우면 모든 거래를 더해요.",
        bank_synced_until="이 날까지의 통장 거래를 장부에 맞췄어요. 통장 내역 올리기로 넣으면 거래내역서 조회기간 끝 날짜로 자동으로 바뀌어요.",
        bank_sync_note="예: 26.12.20 토스 회비 통장과 동기화 및 내역 맞춤. 통장 내역 올리기 화면 위에 보여요.",
    )
    list_display = ["__str__", "monthly_dues_text", "carry_over_text", "carry_over_date", "bank_synced_until", "bank_sync_note"]

    @admin.display(description="월 회비")
    def monthly_dues_text(self, obj):
        return won(obj.monthly_dues)

    @admin.display(description="이월 잔액")
    def carry_over_text(self, obj):
        return won(obj.carry_over)

    def has_add_permission(self, request):
        return not ClubSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
