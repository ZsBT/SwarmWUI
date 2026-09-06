# Frontend Development Notes

The frontend source file is `src/index.html`; its feature documentation is maintained in the repository-root `Frontend.md`.

- **Goal**: Implement a responsive, single-file Vue/Bootstrap SPA.
- **State Management**: Use Vue's reactive data to manage modal state and list refreshes.
- **Error Handling**: Display API errors (received in `{"status": "error", "message": "..."}` format) via a five-second visible status notification.
- **Auto-Refresh**: A global one-minute interval refreshes only the active tab; selecting a tab refreshes it immediately.
- **UX**: Ensure all buttons have tooltips and loading states are indicated during backend requests.
- **Bug Fixes**: Added `Content-Type: text/plain` header to stack deployment request to fix empty file issue.
- **Features**:
    - Added "Force Update" button to service table to trigger a `POST /service/{name}/pull` (force-pull latest registry manifest digest and redeploy). Previously used `POST /service/{name}/update` with an empty body.
    - Added a footer with links to Swagger API documentation and the project repository.
    - Added support for Node Labels: backend now supports listing labels, adding, and deleting labels. Frontend needs to be updated to expose this functionality.
    - Prevented `Actions` column from wrapping in all tables by adding `text-nowrap` Bootstrap class.
    - Image column now shows stripped image name, and displays the image digest (if present) on hover as a tooltip.
    - Added sortable table columns, stable Vue list keys, encoded dynamic URL segments, and error handling for all UI-initiated API requests.
