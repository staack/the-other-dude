# 9.13 interface development

The 9.13 branch starts from the 9.12.5 release. Installation instructions and package versions stay at the last release until release preparation. The screenshots in the [website gallery](website/index.html#screenshots) use fictional devices.

## One interface, two palettes

Beacon is light and Sonar is dark. Use one component tree in both modes. Preserve the active route, device, keyboard focus, and chart range on appearance changes. Pair color with a text label for every device state. Use Space Grotesk for headings, IBM Plex Sans for controls and prose, IBM Plex Mono for technical values, and Lucide icons in the application.

[The website palette](website/palette.css) defines HSL channels by purpose. The frontend Docker build only sees the frontend directory, so the application has a checked-in copy. Run `python3 scripts/sync_visual_assets.py` after changing the palette, favicon, or shared display and body fonts. Run `python3 scripts/sync_visual_assets.py --check` to verify the copies. Both surfaces load their own local font files. Each origin keeps its own appearance selection. The website reads only its own preference, never the portal's persisted state.

## Operator workflow

- The authenticated shell keeps Overview, the existing sidebar routes, command search, and account controls. The three header links open `/operations` with a validated view and optional device ID. The current organization comes from the authenticated session or the super administrator's organization picker.
- Fetch the organization's fleet first. Only IDs matched to that fleet can drive device requests. A different user or organization starts a separate workspace. The map uses the existing cached topology, with inferred subnet edges opt-in. The [operator guide](USER-GUIDE.md#operations-preview) explains refresh intervals and handoff behavior.
- Scope uses the health and per-interface series for the same time range. Time buckets follow the API, with explicit gaps for missing data. Keep the client bucket tests aligned with changes to the metrics router.

## Printed reports and email

Inventory, metrics, alert history and change logs share a print layout with repeated column headings and page numbers. The recovery kit uses the same typography. The asset sync script copies licensed fonts to the backend for offline rendering. Keep long names, empty results and multi-page tables in the print review.

Password reset, SMTP test and alert messages use the shared HTML template in `backend/app/templates/email/message.html`. Keep labels readable without color and include a plain-text alternative. Use inline styles, local font fallbacks and no external images. Test light and dark clients with narrow viewports. Some mail readers apply their own colors.

## Review before release

1. Run the asset check and the frontend build, lint and Vitest suites.
2. Check both themes on the sign-in screen, Overview, all three operations views, mobile navigation, and the public website. Review the console at 100%, 110% and 125% and with reduced motion. Check links, contrast, focus and keyboard navigation.
3. Exercise tenant and role changes, an empty fleet, missing measurements, failed calls, large topologies and keyboard-only selection against a staging installation. Verify that switching modes during an SSH session preserves it.
4. Verify configuration edits and device dialogs on test hardware. Check map layers, four PDF and CSV exports, the printable recovery kit and delivered email in supported mail clients. A simulated fleet can validate layout and downloads but cannot verify router changes or delivery.
