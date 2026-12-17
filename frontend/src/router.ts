import { createRouter, createWebHistory } from 'vue-router'
import { fetchProfile, session } from './api'
import Login from './views/Login.vue'
import Dashboard from './views/Dashboard.vue'
import Meetings from './views/Meetings.vue'
import Meeting from './views/Meeting.vue'
import Transcript from './views/Transcript.vue'
import Minutes from './views/Minutes.vue'
import Review from './views/Review.vue'
import Admin from './views/Admin.vue'
import ModuleCenter from './views/ModuleCenter.vue'
import MyActions from './views/MyActions.vue'

const router = createRouter({
  history: createWebHistory('/minutestrace/'),
  routes: [
    { path: '/login', component: Login, meta: { public: true } },
    { path: '/', component: Dashboard },
    { path: '/meetings', component: Meetings },
    { path: '/actions', component: MyActions },
    { path: '/meetings/:id', component: Meeting },
    { path: '/meetings/:id/transcript', component: Transcript },
    { path: '/meetings/:id/minutes', component: Minutes },
    { path: '/reviews/:id', component: Review },
    { path: '/admin', component: Admin },
    { path: '/meeting-center/management', component: Meetings, meta: { module: 'management' } },
    { path: '/meeting-center/materials', component: ModuleCenter, meta: { module: 'materials' } },
    { path: '/meeting-center/transcription', component: ModuleCenter, meta: { module: 'transcription' } },
    { path: '/meeting-center/minutes', component: ModuleCenter, meta: { module: 'minutes' } },
    { path: '/assistant/review', component: ModuleCenter, meta: { module: 'review' } },
    { path: '/assistant/observability', component: ModuleCenter, meta: { module: 'observability' } },
    { path: '/system/models', component: ModuleCenter, meta: { module: 'models' } },
    { path: '/system/prompts', component: ModuleCenter, meta: { module: 'prompts' } },
    { path: '/organization/departments', component: ModuleCenter, meta: { module: 'departments' } },
    { path: '/organization/employees', component: ModuleCenter, meta: { module: 'employees' } },
  ],
  scrollBehavior: () => ({ top: 0 }),
})

/* The credential lives in an httpOnly cookie, so the guard cannot ask
   the storage whether we are logged in -- it asks the server.  The
   profile in storage is only a cache of the answer. */
router.beforeEach(async to => {
  if (!to.meta.public) {
    if (!session.loggedIn) {
      const profile = await fetchProfile()
      if (!profile) return '/login'
      session.user = profile
    }
    return true
  }
  if (to.path === '/login' && session.loggedIn) return '/'
  return true
})

export default router
