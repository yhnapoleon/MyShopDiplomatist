import unittest

from service.advisor_catalog import body_fit_receipt, catalog_product_id


class BodyFitTests(unittest.TestCase):
    def test_order_option_maps_to_its_store_product_only(self):
        self.assertEqual(catalog_product_id("apparel", "regular-M"), "regular")
        self.assertEqual(catalog_product_id("apparel", "regular"), "regular")
        self.assertIsNone(catalog_product_id("apparel", "regular-M-extra"))
        self.assertIsNone(catalog_product_id("electronics", "regular-M"))

    def test_weight_above_l_at_its_height_boundary(self):
        fit = body_fit_receipt("regular", 180, 80)
        self.assertEqual(fit["matches"], ["XL"])
        self.assertEqual(fit["garment_cm"]["XL"]["胸围"], 108)

    def test_inclusive_boundary_and_per_product_overlap(self):
        self.assertEqual(body_fit_receipt("regular", 180, 78)["matches"], ["L", "XL"])
        self.assertEqual(body_fit_receipt("collab", 180, 80)["matches"], ["L", "XL"])

    def test_no_extrapolation_or_invented_ranges(self):
        for sku, status in [("regular", "outside_table"), ("denim", "garment_measurements_only")]:
            with self.subTest(sku=sku):
                fit = body_fit_receipt(sku, 180, 110)
                self.assertEqual(fit["matches"], [])
                self.assertEqual(fit["status"], status)

