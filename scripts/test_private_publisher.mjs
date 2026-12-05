import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { test } from 'node:test'
import { publish } from './publish_private_feed.mjs'

const content = Buffer.from('{"schemaVersion":1,"collectedAt":"2026-12-05T07:25:00Z","warnings":[]}')
const sha = createHash('sha1').update(`blob ${content.length}\0`).update(content).digest('hex')
const previous = 'a'.repeat(40)
const json = (sha, code = 200) => Response.json({ sha, type: 'file' }, { status: code })

function fake(...replies) {
  const calls = []
  return { calls, request: async (url, options) => {
    calls.push({ url, options })
    assert.match(url, /^https:\/\/api\.github\.com\/repos\/alexmsantos\/ultimahora-data\/contents\//)
    return replies.shift()
  } }
}

test('skips unchanged snapshots and validates before contacting GitHub', async () => {
  const { calls, request } = fake(json(sha))
  assert.equal(await publish({ feed: 'warnings', content, token: 'test-token', request }), 'unchanged')
  assert.equal(calls.length, 1)
  await assert.rejects(publish({ feed: 'warnings', content: Buffer.from('{}'), token: 'test-token', request }))
  assert.equal(calls.length, 1)
})

test('publishes the whole snapshot with the previous SHA', async () => {
  const { calls, request } = fake(json(previous), Response.json({ content: { sha } }, { status: 200 }))
  assert.equal(await publish({ feed: 'warnings', content, token: 'test-token', request }), 'published')
  assert.equal(calls[1].options.method, 'PUT')
  assert.deepEqual(Buffer.from(JSON.parse(calls[1].options.body).content, 'base64'), content)
  assert.equal(JSON.parse(calls[1].options.body).sha, previous)
})

test('does not replace a competing update or a snapshot it cannot read', async () => {
  const { calls, request } = fake(json(previous), json(previous, 409), json('b'.repeat(40)))
  assert.equal(await publish({ feed: 'warnings', content, token: 'test-token', request }), 'superseded')
  assert.equal(calls.length, 3)
  const denied = fake(json(previous, 403))
  await assert.rejects(publish({ feed: 'warnings', content, token: 'test-token', request: denied.request }))
  assert.equal(denied.calls.length, 1)
})

test('does not report verification for an unconfirmed write', async () => {
  const { request } = fake(json(previous), Response.json({ content: { sha: previous } }))
  await assert.rejects(publish({ feed: 'warnings', content, token: 'test-token', request }),
    /Unconfirmed private snapshot write/)
})
