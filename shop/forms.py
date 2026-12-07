from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError

from .models import Branch, CustomerProfile, Service, SiteContent, phone_validator


class CustomerRegistrationForm(forms.Form):
    full_name = forms.CharField(max_length=150)
    email = forms.EmailField(max_length=150)
    phone = forms.CharField(max_length=20, validators=[phone_validator])
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput,
    )
    password2 = forms.CharField(
        label="Confirm password",
        strip=False,
        widget=forms.PasswordInput,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
            )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        user_model = get_user_model()
        if user_model.objects.filter(username__iexact=email).exists():
            raise ValidationError("An account already exists for this email address.")
        return email

    def clean(self):
        cleaned_data = super().clean()
        password1 = cleaned_data.get("password1")
        password2 = cleaned_data.get("password2")
        email = cleaned_data.get("email")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "The passwords do not match.")
        if password1 and email:
            user_model = get_user_model()
            candidate = user_model(username=email, email=email)
            try:
                validate_password(password1, user=candidate)
            except ValidationError as error:
                self.add_error("password1", error)
        return cleaned_data

    def save(self):
        user_model = get_user_model()
        email = self.cleaned_data["email"]
        full_name = self.cleaned_data["full_name"].strip()
        first_name, _, last_name = full_name.partition(" ")
        user = user_model.objects.create_user(
            username=email,
            email=email,
            password=self.cleaned_data["password1"],
            first_name=first_name,
            last_name=last_name,
        )
        CustomerProfile.objects.create(
            user=user,
            full_name=full_name,
            phone=self.cleaned_data["phone"].strip(),
            account_type="customer",
        )
        return user


class RetailerRegistrationForm(forms.Form):
    full_name = forms.CharField(max_length=150, label="Full name")
    business_name = forms.CharField(max_length=150, label="Business name")
    phone = forms.CharField(max_length=20, validators=[phone_validator])
    email = forms.EmailField(max_length=254, label="Email address")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
            )

    def clean_full_name(self):
        return self.cleaned_data["full_name"].strip()

    def clean_business_name(self):
        return self.cleaned_data["business_name"].strip()

    def clean_phone(self):
        return self.cleaned_data["phone"].strip()

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(max_length=254, label="Email address")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs["class"] = (
            "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
        )

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class PasswordResetCodeForm(forms.Form):
    code = forms.RegexField(
        regex=r"^\d{6}$",
        min_length=6,
        max_length=6,
        label="6-digit code",
        error_messages={"invalid": "Enter the 6-digit code from your email."},
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["code"].widget.attrs.update({
            "class": "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3",
            "inputmode": "numeric",
            "autocomplete": "one-time-code",
        })


class PasswordResetSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = (
                "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
            )
            field.widget.attrs["autocomplete"] = "new-password"


class BranchNotificationEmailForm(forms.ModelForm):
    email = forms.EmailField(
        label="Payment receipt email",
        help_text="Paid-order receipts for this branch will be sent to this address.",
    )

    class Meta:
        model = Branch
        fields = ("email",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].widget.attrs["class"] = (
            "mt-2 w-full rounded-lg border border-stone-300 px-3 py-3"
        )


class SiteContentForm(forms.ModelForm):
    class Meta:
        model = SiteContent
        fields = ("title", "subtitle", "description", "image_url")


class ServiceForm(forms.ModelForm):
    class Meta:
        model = Service
        fields = ("title", "description", "icon_or_image", "display_order")


