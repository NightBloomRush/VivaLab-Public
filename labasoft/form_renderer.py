from django.forms import BoundField
from django.forms.renderers import DjangoTemplates
from django.utils.html import format_html


class LabeledBoundField(BoundField):
    def label_tag(self, contents=None, attrs=None, label_suffix=None, tag=None):
        if self.field.required and not self.field.disabled:
            contents = format_html('{} <span class="required-star" aria-hidden="true">*</span>', contents or self.label)
        return super().label_tag(contents, attrs, label_suffix="", tag=tag)


class FormRenderer(DjangoTemplates):
    bound_field_class = LabeledBoundField
