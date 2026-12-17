from django.urls import path
from drf_spectacular.views import SpectacularAPIView

from . import agent_views as agent
from . import deadline_views as dl
from . import inventory_views as inv
from . import views

urlpatterns = [
    path("overview/", views.OverviewView.as_view(), name="overview"),
    path("updates/", views.UpdatesView.as_view(), name="updates"),
    path("sites/<slug:slug>/", views.SiteDetailView.as_view(), name="site-detail"),
    path("apps/", inv.AppsView.as_view(), name="apps"),
    # Not under apps/: "choices" is a valid app slug.
    path("app-choices/", inv.AppChoicesView.as_view(), name="app-choices"),
    path("apps/<slug:slug>/", inv.AppDetailView.as_view(), name="app-detail"),
    path("apps/<slug:slug>/changes/", inv.AppChangesView.as_view(), name="app-changes"),
    path("apps/<slug:slug>/archive/", inv.AppArchiveView.as_view(), name="app-archive"),
    path("apps/<slug:slug>/restore/", inv.AppRestoreView.as_view(), name="app-restore"),
    path("box/", views.BoxView.as_view(), name="box"),
    path("fabric-agent/", views.FabricAgentView.as_view(), name="fabric-agent"),
    path("deadlines/", dl.DeadlinesView.as_view(), name="deadlines"),
    path("deadlines/<int:pk>/", dl.DeadlineDetailView.as_view(), name="deadline"),
    path(
        "deadlines/<int:pk>/delete/",
        dl.DeadlineDeleteView.as_view(),
        name="deadline-delete",
    ),
    path("refresh/<str:source>/", views.RefreshView.as_view(), name="refresh"),
    # Claude's local read (read token, 404 otherwise; blocked by nginx).
    path("agent/snapshot/", agent.AgentSnapshotView.as_view(), name="agent-snapshot"),
    path("agent/sites/<slug:slug>/", agent.AgentSiteView.as_view(), name="agent-site"),
    path("schema/", SpectacularAPIView.as_view(), name="schema"),
]
