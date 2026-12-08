import { createRouter, createWebHistory } from 'vue-router'

const routes = [
  { path: '/', redirect: '/overview' },
  {
    path: '/overview',
    name: 'overview',
    component: () => import('@/views/Overview.vue'),
    meta: { title: '总览', icon: '📊' },
  },
  {
    path: '/skills',
    name: 'skills',
    component: () => import('@/views/Skills.vue'),
    meta: { title: 'Skill 目录', icon: '🧩' },
  },
  {
    path: '/projects',
    name: 'projects',
    component: () => import('@/views/Projects.vue'),
    meta: { title: '应用与项目', icon: '🗂️' },
  },
  {
    path: '/contacts',
    name: 'contacts',
    component: () => import('@/views/Contacts.vue'),
    meta: { title: '找人通讯录', icon: '📇' },
  },
  {
    path: '/automation',
    name: 'automation',
    component: () => import('@/views/Automation.vue'),
    meta: { title: '自动化任务', icon: '🔄' },
  },
  {
    path: '/autoloop',
    name: 'autoloop',
    component: () => import('@/views/Autoloop.vue'),
    meta: { title: '自动化中台', icon: '🤖' },
  },
  {
    path: '/qingtui',
    name: 'qingtui',
    component: () => import('@/views/Qingtui.vue'),
    meta: { title: '轻推工作', icon: '💬' },
  },
  {
    path: '/wiki',
    name: 'wiki',
    component: () => import('@/views/Wiki.vue'),
    meta: { title: '知识库', icon: '📚' },
  },
  {
    path: '/timeline',
    name: 'timeline',
    component: () => import('@/views/Timeline.vue'),
    meta: { title: '时间线', icon: '🕐' },
  },
  {
    path: '/reports',
    name: 'reports',
    component: () => import('@/views/ReportCenter.vue'),
    meta: { title: '报告中心', icon: '📋' },
  },
  {
    path: '/knowledge',
    name: 'knowledge',
    component: () => import('@/views/Knowledge.vue'),
    meta: { title: '知识台账', icon: '🧠' },
  },
  {
    path: '/system',
    name: 'system',
    component: () => import('@/views/System.vue'),
    meta: { title: '系统设置', icon: '⚙️' },
  },
  {
    path: '/archsite',
    name: 'archsite',
    component: () => import('@/views/DocsiteView.vue'),
    meta: { title: '统建架构站', icon: '🏛️' },
  },
  {
    path: '/archify',
    name: 'archify',
    component: () => import('@/views/ArchifyView.vue'),
    meta: { title: '架构图总览', icon: '🏗️' },
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.afterEach((to) => {
  document.title = `${to.meta.title || ''} · 个人项目工作台`
})

export default router