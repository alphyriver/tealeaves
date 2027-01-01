/* On the pages of someone who isn't signed in (#295): what this tab kept for whoever was before, such as their last search
   (search.js) and the rows they selected (selection.js), is gone. session.js does the same on every other page. */
try { sessionStorage.clear(); } catch { /* it kept nothing */ }
