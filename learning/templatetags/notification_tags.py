from django import template
from learning.models import SiteNotification

register = template.Library()

@register.simple_tag(takes_context=True)
def unread_notification_count(context):
    request = context.get("request")
    if not request or not request.user.is_authenticated:
        return 0
    return SiteNotification.objects.filter(recipient=request.user, is_read=False).count()
