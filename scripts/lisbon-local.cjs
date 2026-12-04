const localClock = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Europe/Lisbon', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

function parts(timestamp) {
  return Object.fromEntries(localClock.formatToParts(timestamp).map(({ type, value }) => [type, value]))
}

function asUtc({ year, month, day, hour, minute, second = 0 }) {
  return Date.UTC(year, month - 1, day, hour, minute, second)
}

function publicationDate(label, now) {
  const match = /^(\d{2})\/(\d{2})\s+(\d{2}):(\d{2})$/.exec(label)
  if (!match) return null
  const [day, month, hour, minute] = match.slice(1).map(Number)
  const localNow = parts(now)
  const year = Number(localNow.year) - Number(month > Number(localNow.month))
  return localPublication({ year, month, day, hour, minute })
}

function localPublication({ year, month, day, hour, minute, second = 0 }) {
  const wall = asUtc({ year, month, day, hour, minute, second })
  // Sample the IANA zone on both sides of the requested calendar day.
  const dayMs = 86_400_000
  const candidates = new Set([wall - dayMs, wall, wall + dayMs].map(sample => (
    wall - (asUtc(parts(sample)) - sample)
  )))
  const matching = [...candidates].filter(value => {
    const local = parts(value)
    return Number(local.year) === year && Number(local.month) === month && Number(local.day) === day &&
      Number(local.hour) === hour && Number(local.minute) === minute && Number(local.second) === second
  })
  // Without an upstream offset, a repeated hour cannot identify a unique instant.
  return matching.length === 1 ? new Date(matching[0]).toISOString() : null
}

module.exports = { publicationDate, localPublication }
