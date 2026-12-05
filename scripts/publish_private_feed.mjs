import { appendFileSync } from 'node:fs'
import { createHash, sign } from 'node:crypto'
import { pathToFileURL } from 'node:url'

const repository = 'alexmsantos/ultimahora-data'
const endpoint = 'https://api.github.com'
const paths = {
  weather: 'weather-dist.json',
  indicators: 'digest/indicators.json',
  news: 'digest/digestpt.json',
  warnings: 'weather-warnings.json',
  ine: 'digest/latest--ine.json',
}

const valid = {
  news: data => Array.isArray(data) && data.length === 15 && data.every(group => Array.isArray(group) && group.length &&
    group.every(row => row?.title && row?.media && /^https?:\/\//.test(row?.url) && Number.isFinite(Date.parse(row.date_published)))),
  weather: data => data?.schemaVersion === 1 && Object.keys(data.locations ?? {}).length === 22 &&
    Object.values(data.locations).every(row => Number.isFinite(row.current?.temperature) && Array.isArray(row.daily) && row.daily.length >= 3),
  indicators: data => data?.country === 'PT' && Object.keys(data.indicators ?? {}).length >= 19 &&
    Object.values(data.indicators).every(row => Number.isFinite(row.latest?.value) && Array.isArray(row.history) && row.history.length >= 2),
  warnings: data => data?.schemaVersion === 1 && Number.isFinite(Date.parse(data.collectedAt)) &&
    Array.isArray(data.warnings) && data.warnings.every(row => Date.parse(row?.startTime) < Date.parse(row?.endTime)),
  ine: data => Array.isArray(data) && data.length > 0 && data.every(row => row?.title && /^https?:\/\//.test(row?.link)),
}

function jwt(app, key, time = Date.now()) {
  const now = Math.floor(time / 1000)
  const encode = obj => Buffer.from(JSON.stringify(obj)).toString('base64url')
  const message = [encode({ alg: 'RS256', typ: 'JWT' }), encode({ iat: now - 60, exp: now + 480, iss: app })].join('.')
  return message + '.' + sign('RSA-SHA256', Buffer.from(message), key).toString('base64url')
}

async function github(request, target, token, method = 'GET', body) {
  return request(endpoint + target, {
    method,
    headers: {
      Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json',
      'Content-Type': 'application/json', 'X-GitHub-Api-Version': '2022-11-28',
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    redirect: 'error',
    signal: AbortSignal.timeout(6000),
  })
}

export async function publish({ feed, content, token, request = fetch }) {
  if (!Object.hasOwn(paths, feed) || content.length > 512_000 || !valid[feed](JSON.parse(content))) {
    throw new Error('Invalid snapshot')
  }
  const path = '/repos/' + repository + '/contents/' + paths[feed]
  const sha = createHash('sha1').update(`blob ${content.length}\0`).update(content).digest('hex')
  let previous
  for (let attempt = 0; attempt < 2; attempt++) {
    const current = await github(request, path + '?ref=main', token)
    // The pilot is pre-seeded. A missing file may indicate a wrong repository,
    // branch or permission and must never be treated as a successful read.
    if (!current.ok) throw new Error(`Private snapshot lookup HTTP ${current.status}`)
    const body = await current.json()
    if (!/^[a-f0-9]{40}$/.test(body.sha) || body.type !== 'file') throw new Error('Unexpected snapshot metadata')
    if (body.sha === sha) return 'unchanged'
    if (attempt === 1 && previous !== body.sha) return 'superseded'
    previous = body.sha
    const saved = await github(request, path, token, 'PUT', {
      branch: 'main', sha: previous, content: content.toString('base64'),
      message: `Update ${feed} snapshot`,
    })
    if (saved.ok) {
      if ((await saved.json()).content?.sha !== sha) throw new Error('Unconfirmed private snapshot write')
      return 'published'
    }
    if (saved.status !== 409) throw new Error(`Private snapshot write HTTP ${saved.status}`)
  }
  throw new Error('Private publication conflict')
}

async function main() {
  const feed = process.argv[2]
  const { GITHUB_REF, GITHUB_REPOSITORY, GITHUB_EVENT_NAME, ULTIMAHORA_PRIVATE_PUBLISH_PHASE,
    ULTIMAHORA_WRITER_APP_ID, ULTIMAHORA_WRITER_INSTALLATION, ULTIMAHORA_WRITER_PEM, SNAPSHOT_SHA } = process.env
  if (GITHUB_REF !== 'refs/heads/main' || GITHUB_REPOSITORY !== 'alexmsantos/data' ||
      !['workflow_dispatch', 'repository_dispatch', 'schedule', 'push'].includes(GITHUB_EVENT_NAME)) {
    throw new Error('Untrusted publication context')
  }
  if (!Object.hasOwn(paths, feed)) throw new Error('Unknown feed')
  if (ULTIMAHORA_PRIVATE_PUBLISH_PHASE !== 'all' &&
      !(ULTIMAHORA_PRIVATE_PUBLISH_PHASE === 'weather-indicators' && ['weather', 'indicators'].includes(feed))) {
    console.log('Private publication disabled for this feed')
    return
  }
  if (!/^\d+$/.test(ULTIMAHORA_WRITER_INSTALLATION ?? '') || !ULTIMAHORA_WRITER_APP_ID || !ULTIMAHORA_WRITER_PEM) {
    throw new Error('Missing private publisher configuration')
  }
  if (!/^[a-f0-9]{40}$/.test(SNAPSHOT_SHA ?? '')) throw new Error('Invalid public revision')
  // During the parallel phase the accepted snapshot has already been published.
  // Read only that immutable revision, with no private credential in the request.
  const source = `https://raw.githubusercontent.com/alexmsantos/data/${SNAPSHOT_SHA}/${paths[feed]}`
  const snapshot = await fetch(source, { redirect: 'error', signal: AbortSignal.timeout(6000) })
  if (!snapshot.ok) throw new Error('Public baseline unavailable')
  const content = Buffer.from(await snapshot.arrayBuffer())
  if (content.length > 512_000 || !valid[feed](JSON.parse(content))) throw new Error('Invalid snapshot')
  let assertion
  try {
    assertion = jwt(ULTIMAHORA_WRITER_APP_ID, ULTIMAHORA_WRITER_PEM)
  } catch {
    throw new Error('Invalid private publisher PEM')
  }
  const response = await github(fetch, `/app/installations/${ULTIMAHORA_WRITER_INSTALLATION}/access_tokens`,
    assertion, 'POST', {
      repositories: ['ultimahora-data'], permissions: { contents: 'write' },
    })
  if (!response.ok) throw new Error(`Private publisher authentication HTTP ${response.status}`)
  const { token } = await response.json()
  if (typeof token !== 'string' || !token) throw new Error('Invalid private publisher token')
  try {
    const result = await publish({ feed, content, token })
    console.log('Private snapshot:', result)
    if (process.env.GITHUB_OUTPUT && result !== 'superseded') {
      appendFileSync(process.env.GITHUB_OUTPUT, 'verified=true\n')
    }
  } finally {
    await github(fetch, '/installation/token', token, 'DELETE').catch(() => {})
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    // Only messages produced by the publisher are allowed into public logs.
    const expected = new Set([
      'Untrusted publication context', 'Unknown feed', 'Missing private publisher configuration',
      'Invalid public revision', 'Public baseline unavailable', 'Invalid snapshot',
      'Invalid private publisher PEM', 'Invalid private publisher token',
      'Unexpected snapshot metadata', 'Private publication conflict',
    ])
    const detail = expected.has(error.message) || /^Private (?:publisher authentication|snapshot lookup|snapshot write) HTTP [1-5][0-9]{2}$/.test(error.message)
      ? error.message : 'Unexpected private feed publication failure'
    console.error('::error::' + detail)
    process.exitCode = 1
  })
}
