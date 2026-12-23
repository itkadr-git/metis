## Decisions

The [image generation guide](https://developers.openai.com/api/docs/guides/image-generation#edit-an-image-using-a-mask) specifies `input_image_mask` on the Responses tool. The [Images edits API](https://developers.openai.com/api/reference/resources/images/methods/edit) uses a separate `mask` object for JSON. The [multipart contract](https://github.com/openai/openai-python/blob/main/src/openai/types/image_edit_params.py) defines transparent pixels as editable on the first input image. The binary mask carries this intent; the adapter need not synthesize text or invert the alpha channel.

Parse the supported inline JSON shape only and share validation with multipart after the model policy checks. Check the first source dimensions and decode the PNG mask off the event loop, sharing two worker slots with inline GIF processing. Limit the decoded mask to 16,777,216 pixels and apply the existing binary upload budget. Require a still mask with at least one fully transparent pixel. Keep the input and reference bytes in order, and avoid re-encoding the source raster. Requests without masks use existing processing. Treat upstream rejection as terminal: retrying without a mask would silently change the request.

Diagnostics use the existing bounded shape and upstream summaries. Omit whole payload bodies when they contain inline images or masked edits. Replace reflected inline image data in HTTP errors and failed image events before request-log persistence. Retain the provider's status, classification and parameter. Pass through successful image results and preserve local SSE event provenance.

## Verification

Use temporary SQLite, synthetic images and a loopback HTTP receiver. Compare source bytes, the full alpha plane and exact edit prompt on the wire. Verify one dispatch and one settlement for success. Check malformed inputs, absence of dispatch and reservation on local refusal, a rejected upstream mask, response type, and subsequent successful edits. A live visual check remains separate because a generative model may deviate from mask boundaries.
