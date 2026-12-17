const { parsePublication } = require('./scripts/news-time.cjs');
const rp = require('request-promise');
const fs = require('fs');
const cheerio = require('cheerio');
const url = 'https://eco.sapo.pt/feed/';

rp(url)
  .then(function(xml){
    const $ = cheerio.load(xml, { xml: true });
    const articles = [];
    $('channel > item').slice(0, 12).each((_, node) => {
      const item = $(node);
      const title = item.children('title').text().trim();
      const articleUrl = item.children('link').text().trim();
      const timestamp = parsePublication(item.children('pubDate').text());
      if (title && articleUrl && Number.isFinite(timestamp)) {
        articles.push(title, articleUrl, new Date(timestamp).toISOString());
      }
    });
    if (!articles.length) throw new Error('ECO: nenhuma notícia válida');

    fs.writeFileSync('eco.json', JSON.stringify(Object.assign({}, articles)));
  })
  .catch(function(err){
    console.error(err.message);
    process.exitCode = 1;
  });
