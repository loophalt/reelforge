# Scene images

Drop your own per-scene images in this folder (or anywhere) and reference
them from the script with an `@image:` directive:

```
@title: My Scene
@image: scenes/my-photo.jpg
Narration text for this scene.
```

If the `@image:` value is an existing file, ReelForge uses it as the
scene's still (scaled and cropped to the output size). If it is not a
file, it is treated as an image *prompt* and shown on the generated
still — useful as a placeholder while you produce real artwork with an
image generator, and as a record of what the final image should be.
