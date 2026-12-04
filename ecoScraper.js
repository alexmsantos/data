const { publisherTime } = require('./scripts/news-time.cjs');
const rp = require('request-promise');
const fs = require('fs');
const cheerio = require('cheerio');
const url = 'https://eco.sapo.pt/ultimas/';

rp(url)
  .then(function(html){
    const $ = cheerio.load(html);

    const articles = [];
    $('.card__info > a > h3.card__title').slice(0, 12).each((i, title) => {
      const articleUrl = $('.card__info > a').eq(i).attr('href');
      const published = $('.meta__time > time').eq(i).attr('datetime');
      const timestamp = publisherTime(published);
      if (articleUrl && Number.isFinite(timestamp)) {
        articles.push($(title).text(), articleUrl, new Date(timestamp).toISOString());
      }
    });
    if (!articles.length) throw new Error('ECO: nenhuma data válida');
    console.log(articles);

    const jsonString = JSON.stringify(Object.assign({}, articles))
    fs.writeFile('eco.json', jsonString, function(err){
      console.log('File successfully written! - Check your project directory for the eco.json file');
    });

  })
  .catch(function(err){
    console.error(err.message);
    process.exitCode = 1;
  });
