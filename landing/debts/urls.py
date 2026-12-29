from django.urls import path

from . import views

app_name = 'debts'
urlpatterns = [
    path('', views.index, name='list'),
    path('new/', views.debtor_edit, name='new'),
    path('gmail/', views.mailbox, name='mailbox'),
    path('letter/', views.letter, name='standard'),
    path('attachment/<int:pk>/', views.attachment, name='attachment'),
    path('<int:pk>/', views.detail, name='detail'),
    path('<int:pk>/edit/', views.debtor_edit, name='edit'),
    path('<int:pk>/letter/', views.letter, name='personal'),
    path('<int:pk>/debts/new/', views.debt_edit, name='add_debt'),
    path('<int:pk>/debts/<int:debt_pk>/', views.debt_edit, name='edit_debt'),
    path('<int:pk>/debts/<int:debt_pk>/letter/', views.letter, name='specific'),
]
