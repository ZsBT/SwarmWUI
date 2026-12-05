# TODO

- [ ] Implement the documented `POST /stack` compose-validation endpoint and `GET /stack/{name}` endpoint, or remove them from the API specification if they are not intended to be supported.
- [x] Validate compose YAML, stack names (basic), and handle non-negative replicas (in scale). Content-type and full schema validation still TODO.
- [ ] Add unit tests for validation, Docker SDK error mapping, global-service placement calculations, and image-resolution behavior, plus mocked integration tests for Docker CLI/API workflows.
- [ ] Put an `x` at the (inline) end of the search input box to clear the filter expression
- [ ] Search expression considers node names, too
- [ ] You are running a development build of Vue.  Make sure to use the production build (xxx.prod.js) when deploying for production.
