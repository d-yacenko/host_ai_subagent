public final class Pricing {

    private Pricing() {
    }

    public static int subtotal(int unitPrice, int quantity) {
        return unitPrice * quantity;
    }
}