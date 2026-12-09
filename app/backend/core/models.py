from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone


MODERATION = [('pending', 'На проверке'), ('approved', 'Одобрено'), ('rejected', 'Отклонено')]
APPLICATION_STATUS = [('pending', 'На рассмотрении'), ('accepted', 'Принята'), ('rejected', 'Отклонена'), ('cancelled', 'Отменена')]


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

    class Meta:
        db_table = 'users'
        constraints = [models.UniqueConstraint(Lower('email'), name='users_email_lower_unique')]


class Center(models.Model):
    owner = models.OneToOneField(User, on_delete=models.PROTECT, related_name='owned_center')
    city = models.ForeignKey(City, on_delete=models.PROTECT)
    name = models.CharField(max_length=150)
    description = models.TextField(blank=True)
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
    # Reserved schema field only. This release always writes zero and exposes no payment API.
    booking_fee = models.DecimalField(max_digits=12, decimal_places=2, default=0)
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
            models.CheckConstraint(condition=Q(booking_fee__gte=0) & Q(booking_fee__lte=F('price')), name='cohort_fee_range'),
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
    comment = models.TextField(blank=True)
    decision_reason = models.CharField(max_length=1000, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = 'applications'
        constraints = [models.UniqueConstraint(fields=['student', 'cohort'], name='student_cohort_unique')]
        indexes = [models.Index(fields=['cohort', 'status']), models.Index(fields=['student', 'created_at'])]


class Payment(models.Model):
    """Schema compatibility only. Payments are intentionally not implemented."""
    application = models.OneToOneField(Application, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='KGS')
    status = models.CharField(max_length=20, default='pending')
    idempotency_key = models.CharField(max_length=100, unique=True)
    provider_transaction_id = models.CharField(max_length=150, null=True, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    class Meta: db_table = 'payments'


class TrialTest(models.Model):
    center = models.ForeignKey(Center, on_delete=models.PROTECT, related_name='trial_tests')
    title = models.CharField(max_length=150)
    description = models.TextField(blank=True)
    starts_at = models.DateTimeField()
    duration_minutes = models.PositiveSmallIntegerField(default=210)
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    capacity = models.PositiveSmallIntegerField()
    address = models.CharField(max_length=250)
    class Meta:
        db_table = 'trial_tests'
        constraints = [models.CheckConstraint(condition=Q(capacity__gt=0), name='trial_capacity_positive'), models.CheckConstraint(condition=Q(price__gte=0), name='trial_price_nonnegative')]


class TrialRegistration(models.Model):
    trial_test = models.ForeignKey(TrialTest, on_delete=models.PROTECT, related_name='registrations')
    student = models.ForeignKey(User, on_delete=models.PROTECT)
    contact_name = models.CharField(max_length=150)
    contact_phone = models.CharField(max_length=30)
    status = models.CharField(max_length=20, choices=[('registered', 'Записан'), ('cancelled', 'Отменена'), ('attended', 'Посетил')], default='registered')
    created_at = models.DateTimeField(default=timezone.now)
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
