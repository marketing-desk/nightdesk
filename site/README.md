# The website

The page at [nightdesk-social.vercel.app](https://nightdesk-social.vercel.app). It lives here so that a change which
makes a claim on the page untrue can correct the page as well.

One `index.html` with its styles inside: no framework, no build step, no scripts.
`vercel.json` blocks anything loaded from another site.

```
index.html      the whole page
vercel.json     caching and security headers
robots.txt
assets/
  desk.webp, desk-phone.webp          the photograph at the top, wide and tall
  post-1.webp to post-6.webp          the example post, from docs/img/example/
  agents-light.svg, agents-dark.svg   copies of the diagrams in docs/
  share.jpg                           the picture shown when the link is shared
  lf430.woff2, lf800.woff2            Libre Franklin (SIL Open Font License)
  icon-64.png, icon-180.png
```

Files in `assets/` are cached for a year, so give a changed picture a new name.

To edit it, open `index.html` in a browser. To publish it, from this folder:

```bash
vercel deploy --prod
```

## Rules

- **Every claim traces to this repository**: the README, `docs/` and the code.
- **Nothing is loaded from another site.**
- **No invented proof:** no testimonials or user counts.
- **The alpha status stays visible.**
