/**
 * Return local runtime information without contacting external services.
 * @returns {{ node: string, platform: string, architecture: string }}
 */
exports.get_runtime_info = function () {
  return {
    node: process.version,
    platform: process.platform,
    architecture: process.arch,
  };
};
