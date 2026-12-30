// Vercel Serverless Function entrypoint — runs the same Express app as the local server.
const { createApp } = require('../server/app');

module.exports = createApp({ serveStatic: true });

