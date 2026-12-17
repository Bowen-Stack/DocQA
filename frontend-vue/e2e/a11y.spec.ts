import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'

/**
 * Browser-level regression for the core screens plus an axe scan
 * (0 serious / critical violations). Every API response is mocked at the
 * network layer, so the run is deterministic and needs no backend.
 */

const TS = '2026-12-17T09:00:00Z'

function envelope(data: unknown) {
  return {
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ data, traceId: 'e2e-trace' }),
  }
}

const PROBLEM_401 = {
  status: 401,
  contentType: 'application/problem+json',
  body: JSON.stringify({
    type: 'about:blank',
    title: 'Unauthorized',
    status: 401,
    code: 'USR-AUTH-001',
    detail: '未登录',
    traceId: 'e2e-trace',
  }),
}

const USER = {
  userId: 'u-e2e',
  username: 'e2e',
  status: 'ACTIVE',
  roles: ['USER'],
  accessTokenExpiresIn: 900,
}

const DOCUMENTS = {
  items: [
    {
      documentId: 'doc-1',
      fileName: 'operating-systems.pdf',
      title: '操作系统讲义',
      tags: ['课程'],
      contentType: 'application/pdf',
      sizeBytes: 1024,
      status: 'INDEXED',
      retryCount: 0,
      maxRetry: 3,
      errorCode: null,
      indexVersion: 'v1',
      chunkCount: 12,
      indexedAt: TS,
      createdAt: TS,
      updatedAt: TS,
    },
  ],
  nextCursor: null,
  limit: 20,
}

const CONVERSATIONS = {
  items: [
    {
      conversationId: 'c-1',
      title: '进程调度怎么讲',
      documentScopeIds: ['doc-1'],
      lastMessageAt: TS,
      createdAt: TS,
    },
  ],
  nextCursor: null,
  limit: 20,
}

async function mockApi(page: Page): Promise<void> {
  await page.route('**/api/v1/auth/refresh', (route) => route.fulfill(PROBLEM_401))
  await page.route('**/api/v1/auth/login', (route) =>
    route.fulfill(
      envelope({ accessToken: 'e2e-token', tokenType: 'Bearer', expiresIn: 900 }),
    ),
  )
  await page.route('**/api/v1/auth/me', (route) => route.fulfill(envelope(USER)))
  await page.route('**/api/v1/documents**', (route) => route.fulfill(envelope(DOCUMENTS)))
  await page.route('**/api/v1/conversations**', (route) =>
    route.fulfill(envelope(CONVERSATIONS)),
  )
}

async function expectNoSeriousViolations(page: Page, context: string): Promise<void> {
  const results = await new AxeBuilder({ page }).analyze()
  const blocking = results.violations.filter(
    (v) => v.impact === 'serious' || v.impact === 'critical',
  )
  const summary = blocking.map((v) => ({
    id: v.id,
    impact: v.impact,
    help: v.help,
    nodes: v.nodes.map((n) => ({ target: n.target, failure: n.failureSummary })),
  }))
  expect(summary, `axe serious/critical violations on ${context}`).toEqual([])
}

test.beforeEach(async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await mockApi(page)
})

test('login page has no serious/critical accessibility violations', async ({ page }) => {
  await page.goto('/login')
  await expect(page.getByRole('heading', { name: '登录' })).toBeVisible()
  await expectNoSeriousViolations(page, 'Login')
})

test('sign in, browse documents and ask page', async ({ page }) => {
  await page.goto('/login')
  await page.getByLabel('用户名').fill('e2e')
  await page.getByLabel('密码').fill('e2e-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()

  // Landed on the account home with the mocked overview rows.
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByText('操作系统讲义').first()).toBeVisible()
  await expectNoSeriousViolations(page, 'Home')

  await page.getByRole('link', { name: '文档', exact: true }).click()
  await expect(page).toHaveURL(/\/documents$/)
  await expect(page.getByText('操作系统讲义').first()).toBeVisible()
  await expectNoSeriousViolations(page, 'Documents')

  await page.getByRole('link', { name: '问答', exact: true }).click()
  await expect(page).toHaveURL(/\/ask$/)
  await expect(page.getByText('进程调度怎么讲').first()).toBeVisible()
  await expectNoSeriousViolations(page, 'Ask')
})
