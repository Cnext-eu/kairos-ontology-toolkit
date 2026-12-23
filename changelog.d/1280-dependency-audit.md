### Security
- **pypdf raised to 7.2.0 or later; the dependency audit passes again.** pypdf before 7.2.0
  could use a large amount of memory on a crafted PDF (GHSA-vxwm-8m4v-3m2w). The
  requirement is now `pypdf>=7.2.0,<8`, so hubs get the fix on their next install, not only
  the toolkit's lock. pillow's advisory GHSA-rr9w-vmjp-9cg9 (a crash in `ImageMath` integer
  division) has no fixed release yet. It is recorded as deliberately ignored, with the
  reason: pillow comes in only through python-pptx in the optional `documents` extra, and
  nothing calls `ImageMath`. The audit failure blocked stable releases (#1280).
