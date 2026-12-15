from urllib.parse import urlsplit
from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers
from .models import Category, City, Language, LessonAttendance, Payment, STRIPE_ENVIRONMENTS, TRIAL_RESULT_FORMATS, User


class ContactSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    phone = serializers.RegexField(r'^\+?[0-9 ()-]{9,20}$', error_messages={'invalid': 'Укажите корректный телефон, например +996 555 123 456.'})


class RegisterSerializer(ContactSerializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, max_length=128, trim_whitespace=False)
    password2 = serializers.CharField(write_only=True, max_length=128, trim_whitespace=False)
    role = serializers.ChoiceField(choices=['student', 'center'])

    def validate_email(self, value):
        value = value.lower()
        if User.objects.filter(email__iexact=value).exists(): raise serializers.ValidationError('Такая почта уже зарегистрирована.')
        return value

    def validate(self, data):
        if data['password'] != data['password2']: raise serializers.ValidationError({'password2': ['Пароли не совпадают.']})
        try: password_validation.validate_password(data['password'], User(email=data['email'], full_name=data['name']))
        except DjangoValidationError as error: raise serializers.ValidationError({'password': error.messages})
        return data


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(max_length=128, trim_whitespace=False)


class EmailCodeSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    code = serializers.RegexField(r'^\d{6}$', error_messages={'invalid': 'Введите шестизначный код из письма.'})


class PasswordResetSerializer(EmailCodeSerializer):
    password = serializers.CharField(write_only=True, max_length=128, trim_whitespace=False)
    password2 = serializers.CharField(write_only=True, max_length=128, trim_whitespace=False)

    def validate(self, data):
        if data['password'] != data['password2']:
            raise serializers.ValidationError({'password2': ['Пароли не совпадают.']})
        user = User.objects.filter(email__iexact=data['email']).first()
        if user:
            try: password_validation.validate_password(data['password'], user)
            except DjangoValidationError as error: raise serializers.ValidationError({'password': error.messages})
        return data


class ProfileSerializer(ContactSerializer):
    email = serializers.EmailField(required=False)
    city = serializers.CharField(max_length=100)
    school = serializers.CharField(max_length=150, allow_blank=True, required=False)
    address = serializers.CharField(max_length=250, required=False)
    description = serializers.CharField(max_length=3000, required=False)
    training_description = serializers.CharField(max_length=3000, allow_blank=True, required=False)
    website_url = serializers.URLField(max_length=400, allow_blank=True, required=False)
    instagram_url = serializers.URLField(max_length=400, allow_blank=True, required=False)
    tiktok_url = serializers.URLField(max_length=400, allow_blank=True, required=False)
    facebook_url = serializers.URLField(max_length=400, allow_blank=True, required=False)

    def validate(self, data):
        domains = {
            'website_url': (), 'instagram_url': ('instagram.com',),
            'tiktok_url': ('tiktok.com',), 'facebook_url': ('facebook.com', 'fb.com', 'fb.me'),
        }
        for field, allowed in domains.items():
            if not data.get(field):
                continue
            url = urlsplit(data[field])
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password:
                raise serializers.ValidationError({field: 'Укажите обычную ссылку HTTP или HTTPS.'})
            if allowed and not any(url.hostname == domain or url.hostname.endswith('.' + domain) for domain in allowed):
                raise serializers.ValidationError({field: 'Укажите ссылку на профиль в этой соцсети.'})
        return data

    def validate_city(self, value):
        if not City.objects.filter(name=value).exists(): raise serializers.ValidationError('Выберите существующий город.')
        return value


class ApplicationSerializer(ContactSerializer):
    cohort_id = serializers.IntegerField(min_value=1)
    comment = serializers.CharField(max_length=1000, allow_blank=True, required=False, default='')


class LessonSelectionSerializer(serializers.Serializer):
    date = serializers.DateField(required=False)
    start_time = serializers.TimeField(required=False, input_formats=['%H:%M'])


class LessonMarkSerializer(serializers.Serializer):
    application_id = serializers.IntegerField(min_value=1)
    status = serializers.ChoiceField(choices=[('unmarked', 'Без отметки'), *LessonAttendance.STATUSES])


class LessonAttendanceSerializer(LessonSelectionSerializer):
    date = serializers.DateField()
    start_time = serializers.TimeField(input_formats=['%H:%M'])
    duration_minutes = serializers.IntegerField(min_value=1, max_value=1440, required=False)
    marks = LessonMarkSerializer(many=True)

    def validate_marks(self, value):
        if len({mark['application_id'] for mark in value}) != len(value):
            raise serializers.ValidationError('Укажите одну отметку для каждого ученика.')
        return value


class CourseCheckoutSerializer(serializers.Serializer):
    purpose = serializers.ChoiceField(choices=('booking', 'balance'), required=False)


class PaymentLedgerSerializer(serializers.Serializer):
    q = serializers.CharField(max_length=150, allow_blank=True, required=False)
    status = serializers.ChoiceField(choices=Payment.STATUS, allow_blank=True, required=False)
    method = serializers.ChoiceField(choices=Payment.METHOD, allow_blank=True, required=False)
    purpose = serializers.ChoiceField(choices=Payment.PURPOSE, allow_blank=True, required=False)
    environment = serializers.ChoiceField(choices=STRIPE_ENVIRONMENTS, allow_blank=True, required=False)
    page = serializers.IntegerField(min_value=1, required=False, default=1)


class UserDirectorySerializer(serializers.Serializer):
    q = serializers.CharField(max_length=150, allow_blank=True, default='')
    page = serializers.IntegerField(min_value=1, default=1)


class CourseSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=200)
    description = serializers.CharField(max_length=3000)
    program = serializers.ListField(child=serializers.CharField(max_length=300), min_length=1, max_length=30)
    subject = serializers.CharField(max_length=100)
    is_comprehensive = serializers.BooleanField(default=False)

    def validate_subject(self, value):
        if not Category.objects.filter(name=value).exists(): raise serializers.ValidationError('Выберите существующее направление.')
        return value


class CohortSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    teacher_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), min_length=1)
    language = serializers.CharField(max_length=100)
    start = serializers.DateField()
    end = serializers.DateField()
    schedule = serializers.CharField(max_length=150)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, max_value=1000000)
    booking_fee = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, max_value=1000000, default=0)
    booking_fee_mode = serializers.ChoiceField(choices=['fixed', 'percent'], default='fixed')
    capacity = serializers.IntegerField(min_value=1, max_value=500)
    format = serializers.ChoiceField(choices=['offline', 'online', 'hybrid'])
    discount = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=0, max_value=100, default=0)
    discountUntil = serializers.DateField(required=False, allow_null=True)

    def validate_language(self, value):
        if not Language.objects.filter(name=value).exists(): raise serializers.ValidationError('Выберите язык из списка.')
        return value

    def validate(self, data):
        from django.utils import timezone
        if data['end'] < data['start']: raise serializers.ValidationError('Дата окончания должна быть не раньше начала.')
        if data['booking_fee_mode'] == 'fixed' and data['booking_fee'] > data['price']:
            raise serializers.ValidationError({'booking_fee': ['Бронь не может превышать стоимость курса.']})
        if data['booking_fee_mode'] == 'percent' and data['booking_fee'] > 100:
            raise serializers.ValidationError({'booking_fee': ['Процент брони должен быть от 0 до 100.']})
        if data['discount'] and (not data.get('discountUntil') or data['discountUntil'] < timezone.localdate()):
            raise serializers.ValidationError('Для скидки укажите будущую дату окончания.')
        if len(data['teacher_ids']) != len(set(data['teacher_ids'])):
            raise serializers.ValidationError({'teacher_ids': ['Выберите разных преподавателей.']})
        return data


class TeacherSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=150)
    experience_years = serializers.IntegerField(min_value=0, max_value=60)
    subjects = serializers.ListField(child=serializers.CharField(max_length=100), min_length=1, max_length=10)
    description = serializers.CharField(max_length=1000, allow_blank=True)

    def validate_subjects(self, value):
        subjects = [subject.strip() for subject in value]
        if len(set(subject.lower() for subject in subjects)) != len(subjects):
            raise serializers.ValidationError('Укажите каждый предмет один раз.')
        return subjects


class TrialSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=150)
    subject = serializers.CharField(max_length=100, required=False, default='')
    result_format = serializers.ChoiceField(choices=TRIAL_RESULT_FORMATS, default='subject')
    description = serializers.CharField(max_length=2000)
    starts_at = serializers.DateTimeField()
    duration = serializers.IntegerField(min_value=30, max_value=480)
    capacity = serializers.IntegerField(min_value=1, max_value=500)
    price = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, max_value=1000000)
    address = serializers.CharField(max_length=250)

    def validate_starts_at(self, value):
        from django.utils import timezone
        if value <= timezone.now(): raise serializers.ValidationError('Выберите будущую дату и время.')
        return value


class TrialResultFormatSerializer(serializers.Serializer):
    result_format = serializers.ChoiceField(choices=TRIAL_RESULT_FORMATS)
    subject = serializers.CharField(max_length=100, required=False, allow_blank=True)


class TrialOutcomeSerializer(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=['attended', 'missed', 'publish'])
    score = serializers.IntegerField(min_value=0, max_value=1000, required=False)
    section_scores = serializers.DictField(
        child=serializers.IntegerField(min_value=0, max_value=1000), required=False)
    feedback = serializers.CharField(max_length=3000, allow_blank=True, required=False, default='')

    def validate(self, data):
        if data['outcome'] != 'publish' and ('score' in data or 'section_scores' in data or data['feedback']):
            raise serializers.ValidationError('Баллы и комментарий сохраняются при публикации результата.')
        return data


class ReviewSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    text = serializers.CharField(min_length=10, max_length=2000)


def validated(serializer, data):
    instance = serializer(data=data)
    instance.is_valid(raise_exception=True)
    return instance.validated_data
