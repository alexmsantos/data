const cheerio = require('cheerio')
const { parse } = require('rss-to-json')
const { localPublication } = require('./lisbon-local.cjs')

function parsePublication(value) {
  if (typeof value !== 'string') return NaN
  const stamp = value.trim()
  const day = /^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/i.exec(stamp)
  if (day) {
    const midnight = new Date(day[1] + 'T00:00:00Z')
    if (!Number.isFinite(+midnight) || midnight.toISOString().slice(0, 10) !== day[1]) return NaN
    return Date.parse(stamp)
  }
  if (/^(?:[A-Za-z]{3},\s+)?\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s+\d{2}:\d{2}(?::\d{2})?\s+(?:GMT|UTC|Z|[+-]\d{4})$/i.test(stamp)) {
    return Date.parse(stamp)
  }
  return NaN
}

function publisherTime(value) {
  const offsetTime = parsePublication(value)
  if (Number.isFinite(offsetTime)) return offsetTime
  const match = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})$/.exec(value ?? '')
  if (!match) return NaN
  const [year, month, day, hour, minute, second] = match.slice(1).map(Number)
  return Date.parse(localPublication({ year, month, day, hour, minute, second }))
}

function normalizeFeedDates(xml, parseTime = parsePublication) {
  const $ = cheerio.load(xml, { xml: true })
  $('channel > item, feed > entry').each((_, node) => {
    const item = $(node)
    const published = [item.children('created'), item.children('pubDate'), item.children('published')]
      .map(tag => parseTime(tag.first().text())).find(Number.isFinite)
    if (!Number.isFinite(published)) {
      item.remove()
      return
    }
    const canonical = new Date(published).toISOString()
    item.children('created, pubDate').remove()
    // rss-to-json otherwise substitutes Date.now() when publication is absent.
    item.append($('<created/>').text(canonical))
  })
  return $.xml()
}

function parseNewsFeed(url, parseTime = parsePublication) {
  return parse(url, { timeout: 8000, transformResponse: [xml => normalizeFeedDates(xml, parseTime)] })
}

module.exports = { parsePublication, publisherTime, normalizeFeedDates, parseNewsFeed }
