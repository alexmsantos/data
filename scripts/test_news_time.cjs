const assert = require('node:assert/strict')
const test = require('node:test')
const { parsePublication, publisherTime, normalizeFeedDates } = require('./news-time.cjs')
const { publicationDate } = require('./lisbon-local.cjs')

const contracts = {
  'Público': 'offset',
  'Observador': 'offset',
  'Expresso': 'rss',
  'RTP Notícias': 'rss',
  'Económico': 'rss',
  'Notícias ao Minuto': 'local',
  'SIC Notícias': 'rss',
  'Eco': 'local',
  'CNN Portugal': 'rss',
  'DN': 'offset',
  'CM': 'cm',
  'JN': 'rss',
  'Negócios': 'rss-z',
  'Renascença': 'rss',
  'SOL': 'rss',
}
const spring = ['2026-03-29T00:58:00Z', '2026-03-29T01:03:00Z']
const autumn = ['2026-10-25T00:58:00Z', '2026-10-25T02:03:00Z']
const local = ['2026-03-29 00:58:00', '2026-03-29 02:03:00', '2026-10-25 01:58:00', '2026-10-25 02:03:00']
const expected = [...spring, ...autumn].map(Date.parse)
for (const [media, format] of Object.entries(contracts)) {
  test(media + ' across March and October', () => {
    const stamps = [...spring, ...autumn]
    for (let i = 0; i < stamps.length; i++) {
      const now = new Date(stamps[i])
      const value = format === 'cm'
        ? publicationDate(local[i].slice(8, 10) + '/' + local[i].slice(5, 7) + ' ' + local[i].slice(11, 16), now)
        : format === 'local' ? publisherTime(local[i])
          : format.startsWith('rss') ? parsePublication(now.toUTCString().replace(/GMT$/, format === 'rss-z' ? 'Z' : 'GMT'))
            : parsePublication(stamps[i])
      if (i === 2 && (format === 'cm' || format === 'local')) {
        assert.ok(value === null || Number.isNaN(value))
      } else {
        assert.equal(typeof value === 'string' ? Date.parse(value) : value, expected[i])
      }
    }
  })
}
test('missing publication never becomes the time of collection', () => {
  const xml = '<rss><channel><item><title>Invalid</title></item><item><title>Valid</title><pubDate>2026-03-29T02:03:00+01:00</pubDate></item></channel></rss>'
  const output = normalizeFeedDates(xml)
  assert.ok(output.includes('2026-03-29T01:03:00.000Z'))
  assert.ok(!output.includes('Invalid'))
})
