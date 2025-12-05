import toml
import json
import re

def parse_manifest(content, file_type, include_dev=True):
    if file_type == 'requirements.txt':
        return parse_requirements_txt(content)
    elif file_type == 'setup.py':
        return parse_setup_py(content)
    elif file_type == 'package.json':
        return parse_package_json(content, include_dev)
    elif file_type == 'Cargo.toml':
        return parse_cargo_toml(content, include_dev)
    elif file_type == 'Cargo.lock':
        return parse_cargo_lock(content)
    elif file_type == 'pyproject.toml':
        return parse_pyproject_toml(content, include_dev)
    elif file_type == 'pom.xml':
        return parse_pom_xml(content)
    elif file_type == 'go.mod':
        return parse_go_mod(content)
    elif file_type == 'conanfile.txt':
        return parse_conanfile(content)
    elif file_type == 'vcpkg.json':
        return parse_vcpkg(content)
    elif file_type == 'CMakeLists.txt':
        return parse_cmake(content)
    elif file_type == 'configure':
        return parse_configure(content)
    elif file_type == 'build.gradle' or file_type == 'build.gradle.kts':
        return parse_gradle(content)
    elif file_type == 'build.sbt':
        return parse_sbt(content)
    elif file_type == 'wscript':
        return parse_waf(content)
    elif file_type == 'build.xml':
        return parse_ant(content)
    elif file_type == '.gitmodules':
        return parse_gitmodules(content)
    return []

def parse_package_json(content, include_dev=True):
    try:
        data = json.loads(content)
        deps = list(data.get('dependencies', {}).keys())
        if include_dev:
            deps.extend(list(data.get('devDependencies', {}).keys()))
        return deps
    except:
        return []

def parse_cargo_toml(content, include_dev=True):
    try:
        data = toml.loads(content)
        deps = []
        
        # Standard dependencies
        deps.extend(list(data.get('dependencies', {}).keys()))
        
        if include_dev:
            deps.extend(list(data.get('dev-dependencies', {}).keys()))
            deps.extend(list(data.get('build-dependencies', {}).keys()))
            
        # Workspace dependencies (often used in large monorepos like rust-lang/rust)
        if 'workspace' in data:
            workspace = data['workspace']
            deps.extend(list(workspace.get('dependencies', {}).keys()))
            
        return deps
    except:
        return []

def parse_cargo_lock(content):
    try:
        data = toml.loads(content)
        deps = []
        if 'package' in data:
            for pkg in data['package']:
                # We only want dependencies of the root package(s), but Cargo.lock is flat-ish.
                # It lists all packages and their dependencies.
                # Heuristic: If it has a 'source' (git/registry), it's a dependency.
                # If it has no source, it's likely a workspace member.
                # We want to crawl everything that has a source.
                if 'source' in pkg:
                    # pkg['name'] is the package name
                    deps.append(pkg['name'])
        return list(set(deps))
    except:
        return []

def clean_package_name(name):
    # Remove version specifiers, extras, and environment markers
    # e.g. "requests>=2.0" -> "requests"
    # e.g. "package[extra]" -> "package"
    # e.g. "package; python_version<'3.0'" -> "package"
    
    # First, split by ; to remove markers
    name = name.split(';')[0].strip()
    
    # Match the package name at the start
    # Allowed chars: a-z, A-Z, 0-9, _, -, .
    match = re.match(r'^([a-zA-Z0-9_\-\.]+)', name)
    if match:
        return match.group(1)
    return name

def parse_pyproject_toml(content, include_dev=True):
    try:
        data = toml.loads(content)
        deps = []
        # Poetry
        if 'tool' in data and 'poetry' in data['tool']:
            deps.extend(list(data['tool']['poetry'].get('dependencies', {}).keys()))
            if include_dev:
                deps.extend(list(data['tool']['poetry'].get('dev-dependencies', {}).keys()))
                deps.extend(list(data['tool']['poetry'].get('group', {}).get('dev', {}).get('dependencies', {}).keys()))
        
        # PEP 621
        if 'project' in data:
            raw_deps = data['project'].get('dependencies', [])
            deps.extend([clean_package_name(d) for d in raw_deps])
            
            if include_dev:
                for group in data['project'].get('optional-dependencies', {}).values():
                    deps.extend([clean_package_name(d) for d in group])
        
        # Build System
        if include_dev and 'build-system' in data:
            raw_build = data['build-system'].get('requires', [])
            deps.extend([clean_package_name(d) for d in raw_build])
            
        return deps
    except:
        return []

def parse_requirements_txt(content):
    deps = []
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        # Use helper
        name = clean_package_name(line)
        if name:
            deps.append(name)
    return deps

def parse_pom_xml(content):
    try:
        import xml.etree.ElementTree as ET
        # Remove namespaces to make parsing easier
        content = re.sub(r'xmlns="[^"]+"', '', content, count=1)
        root = ET.fromstring(content)
        deps = []
        for dep in root.findall(".//dependency"):
            group_id = dep.find("groupId")
            artifact_id = dep.find("artifactId")
            if group_id is not None and artifact_id is not None:
                # Maven deps are GroupID:ArtifactID
                deps.append(f"{group_id.text}:{artifact_id.text}")
        return deps
    except Exception:
        return []

def parse_go_mod(content):
    deps = []
    in_require = False
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("require ("):
            in_require = True
            continue
        if line.startswith(")"):
            in_require = False
            continue
            
        if in_require:
            # Inside require block: "module/path v1.2.3"
            parts = line.split()
            if parts:
                deps.append(parts[0])
        elif line.startswith("require "):
            # Single line require: "require module/path v1.2.3"
            parts = line.split()
            if len(parts) >= 2:
                deps.append(parts[1])
    return deps

def parse_conanfile(content):
    deps = []
    in_requires = False
    for line in content.splitlines():
        line = line.strip()
        if line == '[requires]':
            in_requires = True
            continue
        if line.startswith('['):
            in_requires = False
            continue
        
        if in_requires and line:
            # package/version
            parts = line.split('/')
            if parts:
                deps.append(parts[0])
    return deps

def parse_vcpkg(content):
    try:
        data = json.loads(content)
        deps = []
        if 'dependencies' in data:
            for dep in data['dependencies']:
                if isinstance(dep, str):
                    deps.append(dep)
                elif isinstance(dep, dict) and 'name' in dep:
                    deps.append(dep['name'])
        return deps
    except:
        return []

def parse_cmake(content):
    deps = []
    # find_package(Name ...)
    for match in re.finditer(r'find_package\s*\(\s*([a-zA-Z0-9_]+)', content, re.IGNORECASE):
        deps.append(match.group(1))
    # FetchContent_Declare(Name ...)
    for match in re.finditer(r'FetchContent_Declare\s*\(\s*([a-zA-Z0-9_]+)', content, re.IGNORECASE):
        deps.append(match.group(1))
    return list(set(deps))

def parse_gitmodules(content):
    deps = []
    # [submodule "name"]
    # 	path = ...
    # 	url = https://github.com/owner/repo.git
    
    # Simple regex to find URLs
    # url = https://github.com/foo/bar
    for match in re.finditer(r'url\s*=\s*(.+)', content):
        url = match.group(1).strip()
        # Clean up URL to get repo name if possible
        if "github.com" in url:
            parts = url.split("github.com/")[-1].replace(".git", "").split("/")
            if len(parts) >= 2:
                deps.append(f"{parts[0]}/{parts[1]}")
        else:
            # Just add the URL or name, crawler might not resolve it but it's a dependency
            deps.append(url)
            
    return list(set(deps))
    return list(set(deps))

def parse_setup_py(content):
    deps = []
    # Look for install_requires=['dep1', 'dep2']
    # This is a simple regex and won't handle complex dynamic generation
    match = re.search(r'install_requires\s*=\s*\[(.*?)\]', content, re.DOTALL)
    if match:
        raw_list = match.group(1)
        # Extract strings '...' or "..."
        for item in re.finditer(r'[\'"]([a-zA-Z0-9_\-\.]+)[\'"]', raw_list):
            deps.append(clean_package_name(item.group(1)))
    return list(set(deps))

def parse_configure(content):
    deps = []
    # FFmpeg style: _deps="libname" or _deps_any="lib1 lib2"
    # Also standard autotools might use PKG_CHECK_MODULES(NAME, [libname >= 1.0])
    
    # FFmpeg patterns
    for match in re.finditer(r'_deps(?:_any)?="([^"]+)"', content):
        libs = match.group(1).split()
        for lib in libs:
            # Filter out internal variables or flags
            if re.match(r'^[a-zA-Z0-9_\-\.]+$', lib):
                deps.append(lib)
                
    # Autotools PKG_CHECK_MODULES
    for match in re.finditer(r'PKG_CHECK_MODULES\s*\(\s*[a-zA-Z0-9_]+\s*,\s*\[([^\]]+)\]', content):
        # "libname >= 1.0" -> "libname"
        raw_deps = match.group(1).replace('\n', ' ')
        for part in raw_deps.split():
            clean = clean_package_name(part)
            if clean and not any(c in clean for c in ['>', '<', '=', '!']):
                deps.append(clean)
                
    return list(set(deps))

def parse_gradle(content):
    deps = []
    # Regex for Gradle dependencies
    # Matches: configuration "group:artifact:version"
    # Matches: configuration("group:artifact:version")
    # Configurations: implementation, api, compile, testImplementation, etc.
    
    # Common configurations
    configs = r'(?:implementation|api|compile|compileOnly|runtimeOnly|testImplementation|androidTestImplementation|kapt|annotationProcessor)'
    
    # Pattern 1: Short form "group:artifact:version" or 'group:artifact:version'
    # allow optional parentheses for Kotlin DSL
    pattern_short = re.compile(f'{configs}\\s*\\(?\\s*[\'"]([^\'":]+:[^\'":]+)(?::[^\'":]+)?[\'"]\\s*\\)?')
    
    for match in pattern_short.finditer(content):
        deps.append(match.group(1))
        
    return list(set(deps))

def parse_sbt(content):
    deps = []
    # libraryDependencies += "group" % "artifact" % "version"
    # libraryDependencies += "group" %% "artifact" % "version" (scala versioned)
    
    # Regex for single line dependencies
    # Matches: "group" % "artifact"
    # Matches: "group" %% "artifact"
    pattern = re.compile(r'[\'"]([^\'"]+)[\'"]\s*%\%?\s*[\'"]([^\'"]+)[\'"]')
    
    for match in pattern.finditer(content):
        group = match.group(1)
        artifact = match.group(2)
        deps.append(f"{group}:{artifact}")
        
    return list(set(deps))

def parse_waf(content):
    deps = []
    # conf.check_cfg(package='name', ...)
    # conf.check(lib='name', ...)
    
    # check_cfg(package='...')
    for match in re.finditer(r"check_cfg\s*\([^)]*package=['\"]([^'\"]+)['\"]", content):
        deps.append(match.group(1))
        
    # check(lib='...')
    for match in re.finditer(r"check\s*\([^)]*lib=['\"]([^'\"]+)['\"]", content):
        deps.append(match.group(1))
        
    return list(set(deps))

def parse_ant(content):
    deps = []
    # Very basic Ant parsing
    # Look for ivy:retrieve or classpath entries
    # <dependency org="group" name="artifact" rev="version" /> (Ivy)
    
    try:
        # Ivy dependencies
        for match in re.finditer(r'<dependency\s+.*org=["\']([^"\']+)["\'].*name=["\']([^"\']+)["\']', content):
            deps.append(f"{match.group(1)}:{match.group(2)}")
            
        # Classpath libs (heuristic)
        # include name="**/*.jar" -> ignore generic
        # include name="lib/junit.jar" -> junit
        for match in re.finditer(r'include\s+name=["\'].*/([^/]+)\.jar["\']', content):
            name = match.group(1)
            # Filter out version numbers if possible (simple heuristic)
            name = re.sub(r'-\d+(\.\d+)*.*$', '', name)
            deps.append(name)
            
    except:
        pass
        
    return list(set(deps))
