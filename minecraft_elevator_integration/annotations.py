from shapely.geometry import Polygon, box
from shapely.validation import make_valid


def _region_geometry(region):
    points = region['points_xy']
    polygon = Polygon(list(zip(points[::2], points[1::2])))
    # Scene accepts hand-drawn rings; keep both filled lobes at crossings.
    if not polygon.is_valid:
        polygon = make_valid(polygon)
    if not polygon.is_valid or polygon.area <= 0:
        raise RuntimeError('elevator annotation must enclose a valid region')
    return polygon


class Annotations:
    def __init__(self, capabilities, config):
        self.capabilities, self.config = capabilities, config
        self.radius = config.get('robot_radius_m', 0.35)

    def annotation(self, floor, role):
        listing = self.capabilities.mcp('robonix/system/scene/list_regions', 'list_regions')
        if listing['map_id'] != floor:
            raise RuntimeError('floor ID must match the loaded, annotated map ID')
        identifier = self.config['floors'][floor][role]
        regions = [r for r in listing['regions'] if identifier in (r['id'], r['name'])]
        if len(regions) != 1 or regions[0]['stale']:
            raise RuntimeError(f'annotation {identifier!r} is missing, ambiguous or stale')
        return regions[0]

    def region(self, floor, role):
        return _region_geometry(self.annotation(floor, role))

    def seed_pose(self, floor):
        region = self.annotation(floor, 'cabin')
        interior = _region_geometry(region).buffer(-self.radius)
        if interior.is_empty:
            raise RuntimeError('cabin annotation does not fit the robot footprint')
        point = interior.representative_point()
        return point.x, point.y, region.get('theta', 0)

    def footprint(self):
        context = self.capabilities.mcp('robonix/system/scene/get_robot_context', 'get_robot_context')
        if not context['pose_known'] or context['stale']:
            raise RuntimeError('current map pose is unavailable or stale')
        x, y, radius = context['x'], context['y'], self.radius
        return box(x - radius, y - radius, x + radius, y + radius)

    def inside(self, floor, role='cabin'):
        return self.region(floor, role).covers(self.footprint())

    def outside(self, floor):
        return self.region(floor, 'cabin').disjoint(self.footprint())
