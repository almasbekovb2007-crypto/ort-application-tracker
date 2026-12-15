from datetime import timedelta
from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone


MODERATION = [('pending', 'На проверке'), ('approved', 'Одобрено'), ('rejected', 'Отклонено')]
APPLICATION_STATUS = [('pending', 'На рассмотрении'), ('accepted', 'Принята'), ('rejected', 'Отклонена'), ('cancelled', 'Отменена')]
TRIAL_RESULT_FORMATS = [('subject', 'Предметный тест'), ('general', 'Общий тест')]
TRIAL_GENERAL_SECTIONS = ('math', 'analogy', 'reading', 'grammar')


class Lookup(models.Model):
    name = models.CharField(max_length=100, unique=True)
    class Meta:
        abstract = True
    def __str__(self):
        return self.name


class Role(Lookup):
    class Meta: db_table = 'roles'


class City(Lookup):
    class Meta: db_table = 'cities'


class Category(Lookup):
    class Meta: db_table = 'categories'


class Language(Lookup):
    class Meta: db_table = 'languages'


class CatalogRevision(models.Model):
    version = models.PositiveBigIntegerField(default=0)


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra):
        if not email: raise ValueError('Укажите электронную почту.')
        user = self.model(email=self.normalize_email(email).lower(), **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra):
        role, _ = Role.objects.get_or_create(name='admin')
        extra.update(role=role, is_staff=True, is_superuser=True)
        return self.create_user(email, password, **extra)


class User(AbstractBaseUser):
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, blank=True)
    password = models.CharField(max_length=128, db_column='password_hash')
    role = models.ForeignKey(Role, on_delete=models.PROTECT)
    is_blocked = models.BooleanField(default=False)
    email_verified = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    is_superuser = models.BooleanField(default=False)
    city = models.ForeignKey(City, null=True, blank=True, on_delete=models.SET_NULL)
    school_name = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    objects = UserManager()
    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['full_name']

    @property
    def is_active(self): return not self.is_blocked

    @property
    def can_switch_workspace(self):
        return (not self.is_blocked and self.role.name == 'admin'
                and self.email.lower() == settings.ADMIN_EMAIL and hasattr(self, 'owned_center'))

    class Meta:
        db_table = 'users'
        constraints = [models.UniqueConstraint(Lower('email'), name='users_email_lower_unique')]


class Center(models.Model):
    owner = models.OneToOneField(User, on_delete=models.PROTECT, related_name='owned_center')
    city = models.ForeignKey(City, on_delete=models.PROTECT)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    training_description = models.TextField(blank=True)
    website_url = models.URLField(max_length=400, blank=True)
    instagram_url = models.URLField(max_length=400, blank=True)
    tiktok_url = models.URLField(max_length=400, blank=True)
    facebook_url = models.URLField(max_length=400, blank=True)
    address = models.CharField(max_length=250)
    phone = models.CharField(max_length=30)
    verification_status = models.CharField(max_length=20, choices=MODERATION, default='pending')
    rejection_reason = models.CharField(max_length=1000, blank=True)
    color = models.CharField(max_length=20, default='mint')
    mark = models.CharField(max_length=5, default='O')
    created_at = models.DateTimeField(default=timezone.now)
    class Meta:
        db_table = 'centers'
        indexes = [models.Index(fields=['verification_status', 'city'])]


class StudentAvatar(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, primary_key=True)
    image = models.BinaryField()
    updated_at = models.DateTimeField(auto_now=True)


class CenterPhoto(models.Model):
    KINDS = [('general', 'Фотографии'), ('certificate', 'Сертификаты'),
             ('achievement', 'Достижения учеников'), ('profile', 'Фото профиля')]
    center = models.ForeignKey(Center, on_delete=models.CASCADE, related_name='photos')
    image = models.BinaryField()
    caption = models.CharField(max_length=120)
    kind = models.CharField(max_length=16, choices=KINDS, default='general')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['center'], condition=Q(kind='profile'),
                                               name='center_one_profile_photo')]


class CenterFavorite(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='favorite_centers')
    center = models.ForeignKey('Center', on_delete=models.CASCADE, related_name='favorited_by')
    created_at = models.DateTimeField(default=timezone.now)
    class Meta:
        db_table = 'center_favorites'
        constraints = [models.UniqueConstraint(fields=['user', 'center'], name='center_favorite_user_center_unique')]


class CourseFavorite(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='favorite_courses')
    course = models.ForeignKey('Course', on_delete=models.CASCADE, related_name='favorited_by')
    created_at = models.DateTimeField(default=timezone.now)
    class Meta:
        db_table = 'course_favorites'
        constraints = [models.UniqueConstraint(fields=['user', 'course'], name='course_favorite_user_course_unique')]


class Teacher(models.Model):
    center = models.ForeignKey(Center, on_delete=models.CASCADE, related_name='teachers')
    full_name = models.CharField(max_length=150)
    specialization = models.CharField(max_length=150, blank=True)
    subjects = models.JSONField(default=list)
    description = models.CharField(max_length=1000, blank=True)
    experience_years = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(60)])
    class Meta:
        db_table = 'teachers'
        constraints = [models.UniqueConstraint(fields=['center', 'full_name'], name='teacher_center_name_unique')]


class Course(models.Model):
    center = models.ForeignKey(Center, on_delete=models.PROTECT, related_name='courses')
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    title = models.CharField(max_length=200)
    description = models.TextField()
    program = models.JSONField(default=list)
    is_comprehensive = models.BooleanField(default=False)
    moderation_status = models.CharField(max_length=20, choices=MODERATION, default='pending')
    rejection_reason = models.CharField(max_length=1000, blank=True)
    color = models.CharField(max_length=20, default='mint')
    symbol = models.CharField(max_length=10, default='✳')
    class Meta:
        db_table = 'courses'
        indexes = [models.Index(fields=['center', 'moderation_status', 'category'])]


class Cohort(models.Model):
    course = models.ForeignKey(Course, on_delete=models.PROTECT, related_name='cohorts')
    center = models.ForeignKey(Center, on_delete=models.PROTECT)
    teacher = models.ForeignKey(Teacher, on_delete=models.PROTECT)
    teachers = models.ManyToManyField(Teacher, related_name='teaching_cohorts')
    name = models.CharField(max_length=100)
    start_date = models.DateField()
    end_date = models.DateField()
    price = models.DecimalField(max_digits=12, decimal_places=2)
    booking_fee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    booking_fee_mode = models.CharField(max_length=10, choices=[('fixed', 'Фиксированная сумма'), ('percent', 'Процент')], default='fixed')
    capacity = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(500)])
    learning_format = models.CharField(max_length=20, choices=[('offline', 'Очно'), ('online', 'Онлайн'), ('hybrid', 'Смешанный')])
    language = models.ForeignKey(Language, on_delete=models.PROTECT)
    status = models.CharField(max_length=20, choices=[('open', 'Набор открыт'), ('closed', 'Закрыт'), ('completed', 'Завершён')], default='open')
    auto_closed = models.BooleanField(default=False)
    class Meta:
        db_table = 'cohorts'
        constraints = [
            models.CheckConstraint(condition=Q(capacity__gt=0), name='cohort_capacity_positive'),
            models.CheckConstraint(condition=Q(price__gte=0), name='cohort_price_nonnegative'),
            models.CheckConstraint(
                condition=Q(booking_fee__gte=0) & (
                    (Q(booking_fee_mode='fixed') & Q(booking_fee__lte=F('price')))
                    | (Q(booking_fee_mode='percent') & Q(booking_fee__lte=100))
                ),
                name='cohort_fee_range',
            ),
            models.CheckConstraint(condition=Q(end_date__gte=F('start_date')), name='cohort_date_order'),
        ]
        indexes = [models.Index(fields=['course', 'status', 'learning_format', 'language'])]


class Schedule(models.Model):
    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, related_name='schedules')
    day_of_week = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(7)])
    start_time = models.TimeField()
    end_time = models.TimeField()
    class Meta:
        db_table = 'schedules'
        ordering = ['day_of_week', 'start_time']
        constraints = [
            models.UniqueConstraint(fields=['cohort', 'day_of_week', 'start_time'], name='schedule_unique'),
            models.CheckConstraint(condition=Q(day_of_week__gte=1, day_of_week__lte=7), name='schedule_weekday_range'),
            models.CheckConstraint(condition=Q(end_time__gt=F('start_time')), name='schedule_time_order'),
        ]


class Discount(models.Model):
    cohort = models.ForeignKey(Cohort, on_delete=models.CASCADE, related_name='discounts')
    title = models.CharField(max_length=150, default='Ранняя запись')
    percent = models.DecimalField(max_digits=5, decimal_places=2)
    valid_from = models.DateField()
    valid_until = models.DateField()
    class Meta:
        db_table = 'discounts'
        constraints = [
            models.CheckConstraint(condition=Q(percent__gt=0, percent__lte=100), name='discount_percent_range'),
            models.CheckConstraint(condition=Q(valid_until__gte=F('valid_from')), name='discount_date_order'),
        ]


class Application(models.Model):
    student = models.ForeignKey(User, on_delete=models.PROTECT, related_name='applications')
    cohort = models.ForeignKey(Cohort, on_delete=models.PROTECT, related_name='applications')
    status = models.CharField(max_length=20, choices=APPLICATION_STATUS, default='pending')
    contact_name = models.CharField(max_length=150)
    contact_phone = models.CharField(max_length=30)
    price_snapshot = models.DecimalField(max_digits=12, decimal_places=2)
    booking_fee_snapshot = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    comment = models.TextField(blank=True)
    decision_reason = models.CharField(max_length=1000, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = 'applications'
        constraints = [models.UniqueConstraint(fields=['student', 'cohort'], name='student_cohort_unique')]
        indexes = [models.Index(fields=['cohort', 'status']), models.Index(fields=['student', 'created_at'])]


class CourseLesson(models.Model):
    cohort = models.ForeignKey(Cohort, on_delete=models.PROTECT, related_name='lessons')
    date = models.DateField()
    start_time = models.TimeField()
    duration_minutes = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(1440)])

    class Meta:
        ordering = ['-date', '-start_time']
        constraints = [
            models.UniqueConstraint(fields=['cohort', 'date', 'start_time'], name='course_lesson_unique_start'),
            models.CheckConstraint(condition=Q(duration_minutes__range=(1, 1440)), name='course_lesson_valid_duration'),
        ]


class LessonAttendance(models.Model):
    STATUSES = [('attended', 'Присутствовал'), ('missed', 'Пропустил')]
    lesson = models.ForeignKey(CourseLesson, on_delete=models.CASCADE, related_name='attendance')
    application = models.ForeignKey(Application, on_delete=models.PROTECT, related_name='lesson_attendance')
    status = models.CharField(max_length=8, choices=STATUSES)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['lesson', 'application'], name='unique_lesson_attendance'),
        ]


STRIPE_ENVIRONMENTS = [('test', 'Test mode'), ('live', 'Live mode')]


class StripeCustomer(models.Model):
    """One Stripe Customer per ORT user per Stripe environment (test/live).

    A row in status 'pending'/'failed' is the durable outbox entry for creation:
    it is retried lazily on first billing access or by `manage.py sync_stripe_customers`.
    PROTECT keeps a user with Stripe data from being hard-deleted silently.
    """
    STATUS = [('pending', 'Ожидает создания'), ('active', 'Создан'), ('failed', 'Ошибка, будет повторено')]
    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name='stripe_customers')
    environment = models.CharField(max_length=4, choices=STRIPE_ENVIRONMENTS)
    stripe_customer_id = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default='pending')
    # Bumped only after a definitive Stripe rejection; the idempotency key includes it,
    # so an ambiguous network failure is retried with the *same* key (no duplicates).
    attempt = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = 'stripe_customers'
        constraints = [
            models.UniqueConstraint(fields=['user', 'environment'], name='stripe_customer_user_env_unique'),
            models.UniqueConstraint(fields=['environment', 'stripe_customer_id'], condition=Q(stripe_customer_id__isnull=False), name='stripe_customer_id_env_unique'),
            models.CheckConstraint(condition=Q(status='active', stripe_customer_id__isnull=False) | ~Q(status='active'), name='stripe_customer_active_has_id'),
        ]


class CardSetup(models.Model):
    """A Stripe-hosted card setup attempt (Checkout in setup mode)."""
    STATUS = [('pending', 'Ожидает подтверждения'), ('succeeded', 'Карта привязана'), ('failed', 'Ошибка привязки')]
    customer = models.ForeignKey(StripeCustomer, on_delete=models.PROTECT, related_name='card_setups')
    checkout_session_id = models.CharField(max_length=255, null=True, unique=True)
    setup_intent_id = models.CharField(max_length=255, null=True, unique=True)
    status = models.CharField(max_length=10, choices=STATUS, default='pending')
    error_message = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta: db_table = 'card_setups'


class PaymentCard(models.Model):
    """Display-only card data confirmed by verified webhooks. No PAN/CVC is ever stored."""
    customer = models.ForeignKey(StripeCustomer, on_delete=models.PROTECT, related_name='cards')
    stripe_payment_method_id = models.CharField(max_length=255, unique=True)
    brand = models.CharField(max_length=30, blank=True)
    last4 = models.CharField(max_length=4, blank=True)
    exp_month = models.PositiveSmallIntegerField(null=True)
    exp_year = models.PositiveSmallIntegerField(null=True)
    status = models.CharField(max_length=10, choices=[('active', 'Активна'), ('detached', 'Удалена')], default='active')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = 'payment_cards'
        indexes = [models.Index(fields=['customer', 'status'])]


class StripeWebhookEvent(models.Model):
    """Processed Stripe event ids; the unique key makes webhook handling exactly-once."""
    event_id = models.CharField(max_length=255, unique=True)
    event_type = models.CharField(max_length=100)
    environment = models.CharField(max_length=4, choices=STRIPE_ENVIRONMENTS)
    processed_at = models.DateTimeField(default=timezone.now)
    class Meta: db_table = 'stripe_webhook_events'


class Payment(models.Model):
    """An online or cash installment for an accepted course application."""
    STATUS = [('pending', 'Ожидает оплаты'), ('succeeded', 'Оплачено'), ('failed', 'Ошибка оплаты')]
    PURPOSE = [('booking', 'Бронь'), ('balance', 'Остаток курса'), ('trial', 'Пробный тест')]
    METHOD = [('online', 'Онлайн'), ('cash', 'Наличные')]
    application = models.ForeignKey(Application, null=True, blank=True, on_delete=models.PROTECT, related_name='payments')
    trial_registration = models.ForeignKey('TrialRegistration', null=True, blank=True, on_delete=models.PROTECT, related_name='payments')
    purpose = models.CharField(max_length=10, choices=PURPOSE, default='balance')
    method = models.CharField(max_length=10, choices=METHOD, default='online')
    user = models.ForeignKey(User, null=True, on_delete=models.PROTECT, related_name='payments')
    recorded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='recorded_course_payments')
    stripe_customer = models.ForeignKey(StripeCustomer, null=True, on_delete=models.PROTECT, related_name='payments')
    environment = models.CharField(max_length=4, choices=STRIPE_ENVIRONMENTS, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='KGS')
    status = models.CharField(max_length=20, choices=STATUS, default='pending')
    idempotency_key = models.CharField(max_length=100, unique=True)
    attempt = models.PositiveIntegerField(default=0)
    checkout_request = models.JSONField(default=dict, blank=True)
    checkout_session_id = models.CharField(max_length=255, null=True, unique=True)
    provider_transaction_id = models.CharField(max_length=150, null=True, unique=True)
    failure_message = models.CharField(max_length=255, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = 'payments'
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name='payment_amount_positive'),
            models.CheckConstraint(condition=(Q(application__isnull=False, trial_registration__isnull=True) | Q(application__isnull=True, trial_registration__isnull=False)), name='payment_has_one_target'),
        ]


class TrialTest(models.Model):
    center = models.ForeignKey(Center, on_delete=models.PROTECT, related_name='trial_tests')
    title = models.CharField(max_length=150)
    subject = models.CharField(max_length=100, blank=True)
    result_format = models.CharField(max_length=7, choices=TRIAL_RESULT_FORMATS, default='subject')
    description = models.TextField(blank=True)
    starts_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(default=210)
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    capacity = models.PositiveSmallIntegerField()
    address = models.CharField(max_length=250)

    @property
    def ends_at(self):
        return self.starts_at + timedelta(minutes=self.duration_minutes)

    class Meta:
        db_table = 'trial_tests'
        constraints = [models.CheckConstraint(condition=Q(capacity__gt=0), name='trial_capacity_positive'), models.CheckConstraint(condition=Q(price__gte=0), name='trial_price_nonnegative')]


class TrialRegistration(models.Model):
    CONFIRMED_STATUSES = ('registered', 'attended', 'missed')
    trial_test = models.ForeignKey(TrialTest, on_delete=models.PROTECT, related_name='registrations')
    student = models.ForeignKey(User, on_delete=models.PROTECT)
    contact_name = models.CharField(max_length=150)
    contact_phone = models.CharField(max_length=30)
    status = models.CharField(max_length=20, choices=[('pending_payment', 'Ожидает оплаты'), ('registered', 'Записан'), ('cancelled', 'Отменена'), ('attended', 'Посетил'), ('missed', 'Пропущен')], default='registered')
    score = models.PositiveSmallIntegerField(null=True, blank=True)
    result_subject = models.CharField(max_length=100, blank=True)
    preparation_minutes = models.PositiveIntegerField(default=0)
    attendance_confirmed_at = models.DateTimeField(null=True, blank=True)
    result_published_at = models.DateTimeField(null=True, blank=True)
    section_scores = models.JSONField(default=dict, blank=True)
    result_feedback = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    @property
    def confirmed_status(self):
        if self.status in self.CONFIRMED_STATUSES and not self.attendance_confirmed_at:
            return 'registered'
        return self.status

    @property
    def result_total(self):
        if self.result_published_at and self.section_scores:
            return sum(self.section_scores.values())
        return None

    class Meta:
        db_table = 'trial_registrations'
        constraints = [models.UniqueConstraint(fields=['trial_test', 'student'], name='trial_student_unique')]


class Review(models.Model):
    application = models.OneToOneField(Application, on_delete=models.PROTECT, related_name='review')
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    review_text = models.TextField()
    moderation_status = models.CharField(max_length=20, choices=MODERATION, default='pending')
    created_at = models.DateTimeField(default=timezone.now)
    class Meta:
        db_table = 'reviews'
        constraints = [models.CheckConstraint(condition=Q(rating__gte=1, rating__lte=5), name='review_rating_range')]


class AuditLog(models.Model):
    user = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=100)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)
    class Meta: db_table = 'audit_logs'


class Notification(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    title = models.CharField(max_length=150)
    message = models.CharField(max_length=1000)
    link = models.CharField(max_length=500, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    class Meta:
        db_table = 'notifications'
        ordering = ['-created_at']


class EmailCode(models.Model):
    PURPOSES = [('verify', 'Подтверждение почты'), ('reset', 'Сброс пароля')]
    email = models.EmailField(db_index=True)
    purpose = models.CharField(max_length=10, choices=PURPOSES)
    code_hash = models.CharField(max_length=128)
    payload = models.JSONField(default=dict)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    class Meta:
        db_table = 'email_codes'
        indexes = [models.Index(fields=['email', 'purpose', 'created_at'])]


class SocialAccount(models.Model):
    """Link between an ORT user and an external identity (Google `sub`).

    Users are found by (provider, subject), never by email alone. Only the stable
    subject id is stored: Google access/refresh tokens are discarded after sign-in.
    """
    PROVIDERS = [('google', 'Google')]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='social_accounts')
    provider = models.CharField(max_length=20, choices=PROVIDERS)
    subject = models.CharField(max_length=255)
    email_at_link = models.EmailField(max_length=254, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_login_at = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'social_accounts'
        constraints = [
            models.UniqueConstraint(fields=['provider', 'subject'], name='social_provider_subject_unique'),
            models.UniqueConstraint(fields=['user', 'provider'], name='social_user_provider_unique'),
        ]
