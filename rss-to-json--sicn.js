const { parseNewsFeed } = require('./scripts/news-time.cjs');
const fs = require('fs');
// async await
(async () => {

    var rss = await parseNewsFeed('https://rss.impresa.pt/feed/latest/sicnot.rss');

    let jsonStringify = JSON.stringify(rss, null, 3);

    console.log(jsonStringify);

    fs.writeFile('sicnoticias.json', jsonStringify, function(err){
      console.log('File successfully written');
    });

})();
