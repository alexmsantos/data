const { parseNewsFeed, publisherTime } = require('./scripts/news-time.cjs');
const fs = require('fs');
// async await
(async () => {

    var rss = await parseNewsFeed('https://www.noticiasaominuto.com/rss/ultima-hora', publisherTime);

    let jsonStringify = JSON.stringify(rss, null, 3);


    fs.writeFile('noticiasaominuto.json', jsonStringify, function(err){
      console.log('File successfully written');
    });

})();
