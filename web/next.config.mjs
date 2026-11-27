// output "standalone": the build includes only the files needed to run, so the Docker image
// can be small (no full node_modules).
//
// rewrites: the browser calls /api/... on the web server, which forwards it to the API service.
// "api" is found by its service NAME (Docker DNS now, a Kubernetes Service later).
// The gateway (step 3c) will do this routing instead, for both /api and /ws.
export default {
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${process.env.API_URL || "http://api:8000"}/api/:path*` }];
  },
};
