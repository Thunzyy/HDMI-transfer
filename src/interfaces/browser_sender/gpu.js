// Optional WebGL2 backend. Upload packed bytes, never a full RGBA image.
// texelFetch and integer arithmetic keep every RGB444/RGB555 symbol exact.
function createDenseRenderer(canvas) {
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, depth: false });
  if (!gl) return null;
  const program = gl.createProgram();
  function attach(type, source) {
    const shader = gl.createShader(type);
    gl.shaderSource(shader, "#version 300 es\n" + source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  attach(gl.VERTEX_SHADER, `
    void main() {
      gl_Position = vec4(gl_VertexID == 1 ? 3. : -1., gl_VertexID == 2 ? 3. : -1., 0., 1.);
    }`);
  attach(gl.FRAGMENT_SHADER, `
    precision highp float;
    precision highp int;
    uniform highp usampler2D source;
    uniform int bits;
    out vec4 color;
    void main() {
      ivec2 pixel = ivec2(gl_FragCoord.xy);
      int bit = pixel.x * bits * 3;
      int x = bit / 8;
      int y = textureSize(source, 0).y - 1 - pixel.y;
      uint a = texelFetch(source, ivec2(x, y), 0).r;
      uint b = texelFetch(source, ivec2(x + 1, y), 0).r;
      uint c = (bit % 8 + bits * 3 > 16) ? texelFetch(source, ivec2(x + 2, y), 0).r : 0u;
      uint value = ((a << 16) | (b << 8) | c) >> (24 - bit % 8 - bits * 3);
      uint mask = (1u << bits) - 1u;
      uvec3 rgb = uvec3(value >> (bits * 2), value >> bits, value) & mask;
      color = vec4(vec3((rgb * 255u + mask / 2u) / mask) / 255., 1.);
    }`);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
  gl.useProgram(program);
  gl.disable(gl.DITHER);
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  const bits = gl.getUniformLocation(program, "bits");
  let previous = 0;
  return (data, bpc, width, height) => {
    const stride = width * bpc * 3 / 8;
    if (gl.isContextLost() || !Number.isInteger(stride) || data.length !== stride * height) return false;
    if (previous !== bpc || canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
      gl.viewport(0, 0, width, height);
      gl.uniform1i(bits, bpc);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8UI, stride, height, 0, gl.RED_INTEGER, gl.UNSIGNED_BYTE, null);
      if (gl.getError() !== gl.NO_ERROR) return false;
      previous = bpc;
    }
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, stride, height, gl.RED_INTEGER, gl.UNSIGNED_BYTE, data);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    return true;
  };
}
