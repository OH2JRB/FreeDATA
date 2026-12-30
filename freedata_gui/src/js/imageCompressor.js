/**
 * Shrink an image attachment before it is sent: scaled down to fit within
 * maxWidth x maxHeight (never up) and re-encoded in its own format.
 *
 * The browser applies the EXIF orientation when it draws the image. A format
 * the canvas can't write (GIF, BMP, SVG) comes out as PNG, and the file name
 * gets the matching extension.
 *
 * @param {File} file image file
 * @param {object} options maxWidth, maxHeight and quality (0..1, for JPEG and WebP)
 * @returns {Promise<File>} the new image, or `file` itself if it can't be re-encoded
 */
export function compressImage(file, { maxWidth, maxHeight, quality }) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const image = new Image();

    image.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error(`Could not load image ${file.name}`));
    };

    image.onload = () => {
      URL.revokeObjectURL(url);
      const scale = Math.min(
        1,
        maxWidth / image.naturalWidth,
        maxHeight / image.naturalHeight,
      );
      const canvas = document.createElement("canvas");
      canvas.width = Math.floor(image.naturalWidth * scale);
      canvas.height = Math.floor(image.naturalHeight * scale);
      canvas
        .getContext("2d")
        .drawImage(image, 0, 0, canvas.width, canvas.height);

      canvas.toBlob(
        (blob) => {
          // null for an empty canvas, e.g. an SVG without a size of its own
          if (!blob) return resolve(file);
          const name =
            blob.type === file.type
              ? file.name
              : file.name.replace(
                  /\.\w+$/,
                  `.${blob.type.split("/")[1].replace("jpeg", "jpg")}`,
                );
          resolve(new File([blob], name, { type: blob.type }));
        },
        file.type,
        quality,
      );
    };

    image.src = url;
  });
}
